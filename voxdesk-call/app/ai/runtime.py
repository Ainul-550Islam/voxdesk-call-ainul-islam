"""Live entry for governed voice and text.

``invoke`` calls ``app.ai.gateway.govern``. Voice cannot hand Pipecat a
one-shot executor, so ``voice_llm`` runs the same authorization and then the
existing ``build_llm``. ``govern`` does not import this module.

Order, when an utterance is known:

channel, runtime context, effective policy, input guardrails, PII/safety,
approved prompt, tool policy, budget admission, routing, circuit breaker,
timeout, existing gateway, provider, output guardrails, usage/trace, response.

A denied budget, an unpublished production prompt, a client tenant id, or a
client model override never reaches the provider.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, replace

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.llm_factory import LLMChoice
from app.ai.budget import reconcile as reconcile_reservation
from app.ai.budget import release as release_reservation
from app.ai.context import RuntimeContext
from app.ai.gateway import GatewayResult, authorize_live, govern
from app.ai.models import DeadlineExceeded
from app.ai.guardrails.output import enforce as enforce_output
from app.ai.guardrails.input import enforce as enforce_input
from app.ai import trace as trace_mod
from app.auth.dependencies import TenantContext
from app.core.logging import log


@dataclass(frozen=True)
class Prepared:
    choice: LLMChoice
    system_prompt: str | None
    blocked_output: tuple[str, ...]
    timeout_ms: int
    prompt_version: int
    approval_state: str
    trace_id: str
    environment_kind: str
    #: True when admission reserved tokens against a configured ceiling. The
    #: voice pipeline reconciles this reservation to the measured LLM tokens
    #: when the call ends; a reservation that is never reconciled would
    #: permanently shrink the tenant's admission ceiling.
    budget_reserved: bool = False


def guard_spoken_text(text: str, *, blocked_substrings: tuple[str, ...] = ()) -> str:
    """Output gate used by the voice processor and the text loop."""
    checked = enforce_output(text or "", blocked_substrings=blocked_substrings)
    return checked.text


def guard_heard_text(text: str):
    """Input gate for a voice transcript. A signal is not a block."""
    return enforce_input(text or "", channel="voice")


async def invoke(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    text: str,
    executor,
    channel: str = "text",
    environment_kind: str = "production",
    environment_id: uuid.UUID | None = None,
    claimed_tenant_id: uuid.UUID | None = None,
    requested_preset: str | None = None,
    tools: tuple[str, ...] = (),
    tokens_estimate: int = 1,
    request_id: str = "",
    blocked_output: tuple[str, ...] = (),
    record_usage: bool = False,
    call_id: uuid.UUID | None = None,
    principal: str = "user",
) -> GatewayResult:
    """Application entry. Authorization runs first; ``govern`` calls the provider."""
    live = await authorize_live(
        session,
        ctx.tenant,
        channel=channel,
        environment_kind=environment_kind,
        text=text,
        claimed_tenant_id=claimed_tenant_id,
        requested_preset=requested_preset,
        tokens_estimate=tokens_estimate,
        tools=tools,
        principal=principal,
        environment_id=environment_id,
        ctx=ctx,
        request_id=request_id,
        call_id=call_id,
    )
    # ``authorize_live`` admitted the budget, so ``govern`` runs with
    # budget_checked=True and does not own the reservation. This entry owns it:
    # a failed invocation releases the estimate, a completed one reconciles the
    # estimate to the tokens the executor measured.
    try:
        result = await govern(
            session,
            ctx,
            text=text,
            channel=channel,
            environment_kind=environment_kind,
            environment_id=environment_id,
            claimed_tenant_id=claimed_tenant_id,
            executor=executor,
            tokens_estimate=tokens_estimate,
            record_usage=record_usage,
            request_id=live.request_id,
            trace_id=live.trace_id,
            call_id=call_id,
            blocked_output=blocked_output,
            requested_preset=requested_preset,
            budget_checked=True,
            circuit_checked=True,
        )
    except BaseException:
        if live.budget_reserved:
            await release_reservation(session, ctx.tenant_id, tokens_estimate)
        raise
    if live.budget_reserved:
        measured = result.telemetry.get("tokens")
        if result.executed and isinstance(measured, int) and not isinstance(measured, bool):
            await reconcile_reservation(
                session,
                ctx.tenant_id,
                reserved=tokens_estimate,
                actual=measured,
            )
        elif not result.executed:
            await release_reservation(session, ctx.tenant_id, tokens_estimate)
        # Unknown usage keeps the estimate reserved; it is not zero.
    return result


async def voice_llm(
    session: AsyncSession,
    tenant,
    call,
    *,
    temperature: float,
    max_tokens: int,
    blocked_output: tuple[str, ...] = (),
    structured_output_schema: dict | None = None,
    structured_output_strict: bool = True,
):
    """Governed Pipecat adapter. Policy denial happens before ``build_llm``.

    After policy has decided *which* provider the tenant may use, the cost and
    privacy rules in :func:`app.agent.llm_factory.plan_voice_choice` get the last
    word on whether that provider is acceptable for this tenant: a medical or
    otherwise regulated tenant is never voiced on a free tier, even if policy
    allowed it.
    """
    prepared = await prepare_voice(
        session, tenant, call, blocked_output=blocked_output
    )
    from app.agent.llm_factory import build_llm, plan_voice_choice

    planned = plan_voice_choice(
        prepared.choice, industry=getattr(tenant, "industry", None)
    )
    if (planned.provider, planned.model) != (prepared.choice.provider, prepared.choice.model):
        log.warning(
            "llm.voice_choice_overridden",
            requested=f"{prepared.choice.provider}/{prepared.choice.model}",
            using=f"{planned.provider}/{planned.model}",
            industry=getattr(tenant, "industry", None),
        )
        prepared = replace(prepared, choice=planned)

    service = build_llm(
        planned.provider,
        planned.model,
        temperature=temperature,
        max_tokens=max_tokens,
        allow_key_fallback=False,
        structured_output_schema=structured_output_schema,
        structured_output_strict=structured_output_strict,
    )
    return service, prepared


def governed_llm_failover(primary, prepared: Prepared, runtime_cfg, *, tenant=None):
    """Wrap the governed LLM in the failover chain the tenant is allowed to use.

    The chain comes from the runtime config (`llm_fallback_providers`) and is
    filtered twice before anything is built:

    * by :func:`app.agent.llm_factory.permitted_fallback_order` — a regulated
      tenant never lands on a free tier, everyone else never lands on a paid
      provider unless ``ALLOW_PAID_LLM_FALLBACK`` is on;
    * by ``is_provider_configured`` — an unset key cannot be a candidate.

    Live voice had no LLM failover at all before this: a single provider error
    ended the conversation, while STT and TTS had already been wrapped.
    """
    from app.agent.llm_factory import (
        PRESETS,
        FALLBACK_PRESETS,
        build_llm,
        permitted_fallback_order,
    )
    from app.agent.providers.failover import FailoverServiceWrapper
    from app.agent.providers.registry import is_provider_configured

    industry = getattr(tenant, "industry", None)
    permitted = permitted_fallback_order(industry=industry)
    builders: list = []
    for provider in getattr(runtime_cfg, "llm_fallback_providers", ()) or ():
        provider = str(provider).lower()
        if provider not in permitted:
            log.warning(
                "llm.fallback_refused_by_policy",
                provider=provider,
                industry=industry,
            )
            continue
        if not is_provider_configured("llm", provider):
            continue
        preset = PRESETS[FALLBACK_PRESETS[provider]]
        builders.append(
            (
                provider,
                lambda p=provider, m=preset.model: build_llm(
                    p,
                    m,
                    temperature=float(getattr(runtime_cfg, "temperature", 0.6)),
                    max_tokens=int(getattr(runtime_cfg, "max_tokens", 300)),
                    allow_key_fallback=False,
                ),
            )
        )
    if not builders:
        return primary
    return FailoverServiceWrapper(
        stage="llm",
        primary=(prepared.choice.provider, primary),
        fallbacks=builders,
    )


async def prepare_voice(
    session: AsyncSession,
    tenant,
    call,
    *,
    blocked_output: tuple[str, ...] = (),
) -> Prepared:
    environment_id = getattr(call, "environment_id", None)
    kind = await _environment_kind(session, tenant.id, environment_id)
    live = await authorize_live(
        session,
        tenant,
        channel="voice",
        environment_kind=kind,
        text="",
        check_input=False,
        tokens_estimate=1,
        environment_id=environment_id,
        call_id=getattr(call, "id", None),
        principal="agent_runtime",
        request_id=str(getattr(call, "id", "") or ""),
    )
    return Prepared(
        choice=live.choice,
        system_prompt=live.prompt.get("body"),
        blocked_output=blocked_output,
        timeout_ms=live.deadline_ms,
        prompt_version=int(live.prompt.get("version") or 0),
        approval_state=str(live.prompt.get("approval_state") or ""),
        trace_id=live.trace_id,
        environment_kind=kind,
        budget_reserved=live.budget_reserved,
    )


async def govern_text_reply(agent, history, user_text: str) -> dict:
    """Governed text boundary; missing tenant session fails before any SDK call.

    A live channel handler loads policy, prompt approval, budget and deadline
    before the existing provider loop. Provider completions remain in the
    canonical agent adapters ``_complete_openai`` / ``_complete_anthropic``.
    """
    session = getattr(agent.handlers, "session", None)
    channel = agent.channel or "text"
    if session is None:
        # A production reply must not fall through to the provider loop when
        # tenant/environment policy, prompt approval, budget, trace, and usage
        # cannot be established. ``complete_turn`` remains an internal
        # provider-loop primitive for deterministic unit tests only.
        from app.ai.models import GovernanceError

        raise GovernanceError(
            "Authenticated runtime context is required",
            code="runtime_context_missing",
            status_code=403,
        )

    call = getattr(agent.handlers, "call", None)
    environment_id = getattr(call, "environment_id", None)
    kind = await _environment_kind(session, agent.tenant.id, environment_id)
    live = await authorize_live(
        session,
        agent.tenant,
        channel="text" if channel != "voice" else "voice",
        environment_kind=kind,
        text=user_text,
        tokens_estimate=1,
        environment_id=environment_id,
        call_id=getattr(call, "id", None),
        principal="agent_runtime",
    )
    if live.prompt.get("body"):
        agent._runtime_prompt = live.prompt["body"]
    try:
        try:
            async with asyncio.timeout(max(live.deadline_ms, 1) / 1000):
                result = await agent.complete_turn(history, user_text)
        except TimeoutError as exc:
            raise DeadlineExceeded("Text AI invocation exceeded its governed deadline") from exc
    except BaseException as exc:
        # Provider failures feed the shared breaker; local/tool failures do not
        # masquerade as a provider outage. Release the admission reservation.
        from app.agent.errors import ProviderError
        from app.ai import circuit_breaker

        if isinstance(exc, ProviderError):
            await circuit_breaker.record_failure_shared(agent.provider)
        if live.budget_reserved:
            await release_reservation(session, agent.tenant.id, 1)
        raise
    else:
        from app.ai import circuit_breaker

        await circuit_breaker.record_success_shared(agent.provider)
    result["reply"] = guard_spoken_text(
        result["reply"], blocked_substrings=tuple(getattr(agent, "_blocked_output", ()) or ())
    )
    tokens = result.get("tokens")
    if live.budget_reserved and isinstance(tokens, int) and not isinstance(tokens, bool):
        # Reconcile the admitted estimate independently of telemetry/billing.
        # A ledger outage must not strand an already-consumed reservation.
        await reconcile_reservation(
            session, agent.tenant.id, reserved=1, actual=max(tokens, 0)
        )
    usage_recorded = False
    cost_known = False
    provider_cost = None
    if isinstance(tokens, int) and not isinstance(tokens, bool):
        from app.ai.usage import record

        recorded = await record(
            session,
            tenant_id=agent.tenant.id,
            tokens=tokens,
            request_id=live.trace_id,
            provider=agent.provider,
            model=agent.model,
            environment_id=environment_id,
            call_id=getattr(call, "id", None),
        )
        usage_recorded = bool(recorded["recorded"])
        cost_known = bool(recorded["cost_known"])
        provider_cost = recorded["provider_cost_usd"]
    trace_mod.finish(
        {
            "trace_id": live.trace_id,
            "request_id": live.request_id,
            "tenant_id": str(agent.tenant.id),
            "channel": channel,
            "call_id": "" if call is None else str(getattr(call, "id", "")),
            "turn_id": "",
        },
        provider=agent.provider,
        model=agent.model,
        status="completed",
        outcome="completed",
        executed=True,
        cost_known=cost_known,
        usage_recorded=usage_recorded,
        provider_cost_usd=provider_cost,
        prompt_version=live.prompt.get("version") or 0,
        approval_state=live.prompt.get("approval_state") or "",
        guardrail=live.guardrail,
        principal="agent_runtime",
        environment_id="" if environment_id is None else str(environment_id),
        tokens=(tokens if isinstance(tokens, int) and not isinstance(tokens, bool) else None),
    )
    return result


async def _environment_kind(session, tenant_id, environment_id) -> str:
    if environment_id is None:
        return "production"
    from app.db.models import Environment

    env = await session.get(Environment, environment_id)
    if env is None or env.tenant_id != tenant_id:
        return "production"
    return env.kind or "production"


def open_context(
    *,
    tenant_id,
    channel: str,
    environment_kind: str,
    principal: str,
    request_id: str,
    trace_id: str,
    environment_id=None,
    call_id=None,
    user_id=None,
) -> RuntimeContext:
    return RuntimeContext(
        tenant_id=tenant_id,
        environment_id=environment_id,
        environment_kind=environment_kind,
        channel=channel,
        principal=principal,
        request_id=request_id,
        trace_id=trace_id,
        call_id=call_id,
        user_id=user_id,
    )
