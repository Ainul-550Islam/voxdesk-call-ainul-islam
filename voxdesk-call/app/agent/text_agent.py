"""
The text brain: one LLM loop shared by SMS, WhatsApp and web chat.

The voice pipeline (pipecat) cannot be reused here -- it is a streaming audio
graph. Text channels are request/response, so they get their own small agent
that reuses the *same* tools, the same prompt rules and the same LLM presets.
That way a business gets identical answers whether the customer calls or texts.
"""
from __future__ import annotations

import json
from typing import Any

import structlog

from app.agent.errors import classify_provider_exception
from app.agent.functions import TOOL_SCHEMAS as FUNCTION_SCHEMAS, FunctionHandlers
from app.agent.llm_factory import api_key_for, resolve, validate_llm_config
from app.agent.prompts import build_system_prompt

log = structlog.get_logger()

MAX_TOOL_ROUNDS = 4          # stop runaway tool loops
SMS_SAFE_LENGTH = 300        # keep replies inside 2 SMS segments


# ------------------------------------------------------------ text shaping ---

def shape_for_channel(text: str, channel: str) -> str:
    """Voice rules and text rules differ. Do not send 25-word voice text to SMS."""
    text = (text or "").strip()
    if channel == "sms":
        if len(text) > SMS_SAFE_LENGTH:
            cut = text[:SMS_SAFE_LENGTH].rsplit(". ", 1)[0]
            text = (cut + "." if cut else text[:SMS_SAFE_LENGTH - 1] + "\u2026")
    elif channel == "whatsapp":
        # WhatsApp allows 4096 chars and renders *bold*; nothing to trim.
        pass
    return text


def channel_rules(channel: str, business: str) -> str:
    if channel == "sms":
        return (
            "\n\nCHANNEL: SMS.\n"
            "- Keep replies under 300 characters. Texts cost money.\n"
            "- No markdown, no emoji, no bullet lists.\n"
            "- Never send more than one message per reply.\n"
            f"- Sign off only on the first message of a thread: '- {business}'.\n"
        )
    if channel == "whatsapp":
        return (
            "\n\nCHANNEL: WhatsApp.\n"
            "- Conversational and warm, but under 4 sentences.\n"
            "- You may use *bold* for a time or a price. No headers, no tables.\n"
            "- One question at a time.\n"
        )
    return (
        "\n\nCHANNEL: Web chat.\n"
        "- Short paragraphs. You may use short bullet lists.\n"
    )


# ------------------------------------------------------------------ client ---

def _openai_style_client(provider: str, api_key: str):
    """OpenAI and Google (via its OpenAI-compatible endpoint) share this path."""
    from openai import AsyncOpenAI
    if provider == "google":
        return AsyncOpenAI(
            api_key=api_key,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        )
    return AsyncOpenAI(api_key=api_key)


async def _complete_openai(client, model, messages, tools, temperature, *, provider: str):
    """One OpenAI-compatible completion, with the network call classified.

    Only the request is guarded: a failure *inside* the request becomes a typed
    :class:`~app.agent.errors.ProviderError`, while reading the response stays
    unguarded on purpose — if our parsing breaks, that is our bug and must
    surface as itself, not be dressed up as a provider outage.

    Returns ``(text, tool_calls, raw_message, tokens)``. ``tokens`` is the
    provider-reported total for this completion, or ``None`` when the response
    carries no usage block — an unknown count is never reported as zero.
    """
    try:
        resp = await client.chat.completions.create(
            model=model, messages=messages, tools=tools,
            tool_choice="auto", temperature=temperature, max_tokens=400,
        )
    except Exception as exc:                      # noqa: BLE001 — classified below
        raise classify_provider_exception(exc, provider=provider) from exc
    msg = resp.choices[0].message
    calls = [
        {"id": c.id, "name": c.function.name, "args": json.loads(c.function.arguments or "{}")}
        for c in (msg.tool_calls or [])
    ]
    usage = getattr(resp, "usage", None)
    total = getattr(usage, "total_tokens", None)
    measured = (
        total
        if isinstance(total, int) and not isinstance(total, bool) and total >= 0
        else None
    )
    return msg.content or "", calls, msg, measured


async def _complete_anthropic(api_key, model, system, messages, tools, temperature, *,
                              provider: str):
    """One Anthropic completion, classified the same way as the OpenAI path.

    Returns ``(text, tool_calls, raw_response, tokens)`` where ``tokens`` is
    ``input_tokens + output_tokens`` from the usage block, or ``None`` when the
    response reports no usage.
    """
    from anthropic import AsyncAnthropic
    client = AsyncAnthropic(api_key=api_key)
    try:
        resp = await client.messages.create(
            model=model, system=system, messages=messages, max_tokens=400,
            temperature=temperature,
            tools=[
                {
                    "name": t["function"]["name"],
                    "description": t["function"]["description"],
                    "input_schema": t["function"]["parameters"],
                }
                for t in tools
            ],
        )
    except Exception as exc:                      # noqa: BLE001 — classified below
        raise classify_provider_exception(exc, provider=provider) from exc
    text = "".join(b.text for b in resp.content if b.type == "text")
    calls = [
        {"id": b.id, "name": b.name, "args": b.input}
        for b in resp.content if b.type == "tool_use"
    ]
    usage = getattr(resp, "usage", None)
    input_tokens = getattr(usage, "input_tokens", None)
    output_tokens = getattr(usage, "output_tokens", None)
    tokens = None
    input_measured = (
        input_tokens
        if isinstance(input_tokens, int) and not isinstance(input_tokens, bool) and input_tokens >= 0
        else None
    )
    output_measured = (
        output_tokens
        if isinstance(output_tokens, int) and not isinstance(output_tokens, bool) and output_tokens >= 0
        else None
    )
    if input_measured is not None and output_measured is not None:
        tokens = input_measured + output_measured
    return text, calls, resp, tokens


# ------------------------------------------------------------------- agent ---

class TextAgent:
    """Stateless per-request; history is passed in and returned.

    The constructor resolves two different things, from two different places:

    * **selection** — ``resolve(tenant)`` picks the provider/model the tenant
      asked for (an :class:`~app.agent.llm_factory.LLMChoice`);
    * **credential** — ``validate_llm_config`` reads the provider's API key from
      configuration (``app.core.config.settings``) and raises a typed
      ``ProviderConfigurationError`` when it is missing.

    ``self.provider``/``self.model``/``self.api_key`` keep their existing names
    because callers read them (and ``reply()`` reports the first two back), but
    the provider/model pair is now validated against a real key at construction
    time instead of being unpacked from a selection object that never carried a
    key.
    """

    def __init__(self, tenant, handlers: FunctionHandlers, channel: str = "sms"):
        self.tenant = tenant
        self.handlers = handlers
        self.channel = channel
        selection = resolve(tenant)                     # which AI the tenant wants
        self.selection = selection
        validated = validate_llm_config(selection)      # unknown provider / missing key
        self.provider = validated.provider
        self.model = validated.model
        self.api_key = api_key_for(validated.provider)  # credential, from settings

    def system_prompt(self) -> str:
        override = getattr(self, "_runtime_prompt", None)
        if override:
            return override + channel_rules(self.channel, self.tenant.name)
        base = build_system_prompt(self.tenant, provider=self.provider)
        # The voice prompt forbids long answers in *words*; text needs its own cap.
        base = base.replace("Maximum 25 words", "Maximum 45 words")
        return base + channel_rules(self.channel, self.tenant.name)

    def _guard_reporter(self, used_tools: list[str]):
        """The withheld-sentence hook for text channels.

        Written to ``claim_checks`` when a session is available (the webhooks and
        the chat API hand one in); otherwise the count reaches the log only, which
        is the honest fallback rather than a silent pass.
        """

        async def report(verdict) -> None:
            session = getattr(self.handlers, "session", None)
            tenant = getattr(self.tenant, "id", None)
            if session is None or tenant is None:
                log.info(
                    "text_agent.claim_withheld",
                    channel=self.channel,
                    reasons=list(verdict.reasons),
                    tools=used_tools,
                )
                return
            from app.trust.guard import persist_verdict

            await persist_verdict(session, tenant_id=tenant, verdict=verdict)

        return report

    async def _run_tool(self, name: str, args: dict) -> dict:
        from app.ai.guardrails.tool_policy import agent_runtime_decision

        verdict = agent_runtime_decision(name)
        if not verdict.allowed:
            return {"ok": False, "message": "That action is not allowed."}
        return await self.handlers.dispatch(name, args)

    async def reply(self, history: list[dict[str, Any]], user_text: str) -> dict:
        """history is [{'role':'user'|'assistant','content':str}, ...]"""
        from app.ai.runtime import govern_text_reply

        return await govern_text_reply(self, history, user_text)

    async def complete_turn(self, history: list[dict[str, Any]], user_text: str) -> dict:
        """Provider loop. Live callers reach this only after ``govern_text_reply``."""
        system = self.system_prompt()
        messages = list(history) + [{"role": "user", "content": user_text}]
        used_tools: list[str] = []
        tokens_total = 0
        tokens_seen = False
        tokens_complete = True

        for _ in range(MAX_TOOL_ROUNDS):
            if self.provider == "anthropic":
                text, calls, _raw, turn_tokens = await _complete_anthropic(
                    self.api_key, self.model, system, messages,
                    FUNCTION_SCHEMAS, self.tenant.temperature, provider=self.provider,
                )
                if isinstance(turn_tokens, int) and not isinstance(turn_tokens, bool):
                    tokens_total += turn_tokens
                    tokens_seen = True
                else:
                    tokens_complete = False
                if not calls:
                    break
                messages.append({"role": "assistant", "content": [
                    {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]}
                    for c in calls
                ]})
                results = []
                for c in calls:
                    used_tools.append(c["name"])
                    out = await self._run_tool(c["name"], c["args"])
                    results.append({
                        "type": "tool_result", "tool_use_id": c["id"],
                        "content": json.dumps(out),
                    })
                messages.append({"role": "user", "content": results})
            else:
                client = _openai_style_client(self.provider, self.api_key)
                convo = [{"role": "system", "content": system}] + messages
                text, calls, raw, turn_tokens = await _complete_openai(
                    client, self.model, convo, FUNCTION_SCHEMAS, self.tenant.temperature,
                    provider=self.provider,
                )
                if isinstance(turn_tokens, int) and not isinstance(turn_tokens, bool):
                    tokens_total += turn_tokens
                    tokens_seen = True
                else:
                    tokens_complete = False
                if not calls:
                    break
                messages.append(raw.model_dump(exclude_none=True))
                for c in calls:
                    used_tools.append(c["name"])
                    out = await self._run_tool(c["name"], c["args"])
                    messages.append({
                        "role": "tool", "tool_call_id": c["id"],
                        "content": json.dumps(out),
                    })
        else:
            text = "Let me have someone get back to you on that."

        from app.ai.guardrails.output import enforce as enforce_output

        checked = enforce_output(
            text, blocked_substrings=tuple(getattr(self, "_blocked_output", ()) or ())
        )
        if not checked.allowed:
            text = checked.text

        # P4: the same Truth Guard the voice path runs, on the same evidence the
        # tools recorded, because a wrong price in an SMS is just as binding as a
        # wrong price on a call. Withheld sentences are replaced, never repaired.
        from app.trust.evidence import CallEvidence
        from app.trust.guard import TruthGuard

        ledger = getattr(self.handlers, "evidence", None)
        # With no ledger (a handler double in a test, or a tool-less agent) the
        # evidence is empty, so any new claim is withheld rather than trusted.
        evidence = ledger.snapshot() if ledger is not None else CallEvidence()
        guard = TruthGuard(on_withheld=self._guard_reporter(used_tools))
        text = await guard.check_text(text, evidence)

        reply_text = shape_for_channel(text, self.channel)
        log.info("text_agent.reply", channel=self.channel,
                 provider=self.provider, tools=used_tools)
        return {
            "reply": reply_text,
            "tools_used": used_tools,
            "provider": self.provider,
            "model": self.model,
            # Provider-measured tokens for the whole turn (every tool round
            # included). ``None`` when no completion reported usage — the
            # governed boundary records usage only from a measured count.
            "tokens": tokens_total if tokens_seen and tokens_complete else None,
        }
