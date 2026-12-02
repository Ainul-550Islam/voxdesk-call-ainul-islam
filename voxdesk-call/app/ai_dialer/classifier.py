"""Single-call outcome-classification adapter with strict JSON parsing.

The injected transport and usage recorder must be wired to authenticated,
reviewed services. Regex redaction is best effort, not a PII guarantee; do not
log prompts or transcripts. No live model, credential or billing integration
is supplied here. Any failure returns None, which callers map to Other.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
from typing import Awaitable, Callable

from app.gdpr.redact import redact
from .outcomes import OutcomeRule


@dataclass(frozen=True)
class ClassifierRequest:
    prompts: tuple[tuple[str, str], ...] = field(repr=False)
    transcript: tuple[str, ...] = field(repr=False)
    temperature: int = 0


@dataclass(frozen=True)
class ModelReply:
    json_text: str = field(repr=False)
    input_tokens: int
    output_tokens: int
    provider_ref: str | None = field(default=None, repr=False)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


async def classify(
    rules: tuple[OutcomeRule, ...], transcript: tuple[str, ...], *,
    transport: Callable[[ClassifierRequest], Awaitable[ModelReply]],
    record_usage: Callable[[ModelReply], Awaitable[None]],
    timeout_seconds: float = 15.0,
) -> str | None:
    """Return a known outcome ID or None after a single model request.

    Redact both prompt instructions and last 100 transcript entries. Exactly
    {"outcome_id": string|null} is accepted, with no duplicate or extra keys.
    Record a typed nonnegative token usage response even for invalid JSON.
    Cancellation propagates. Timeouts cannot prove remote work stopped and
    local billing callbacks cannot guarantee remote usage reconciliation.
    """
    if not isinstance(rules, tuple) or not rules or len(rules) > 100:
        raise ValueError("1..100 prompt rules are required")
    if not isinstance(transcript, tuple) or any(not isinstance(x, str) for x in transcript):
        raise ValueError("transcript must be a tuple of strings")
    if not callable(transport) or not callable(record_usage):
        raise ValueError("transport and usage recorder are required")
    if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 120:
        raise ValueError("timeout must be positive and at most 120 seconds")
    ids: set[str] = set()
    prompts: list[tuple[str, str]] = []
    for rule in rules:
        if (not isinstance(rule, OutcomeRule) or rule.kind != "prompt" or not isinstance(rule.id, str)
                or not rule.id.strip() or not isinstance(rule.prompt, str) or not rule.prompt.strip()):
            raise ValueError("invalid prompt rule")
        if rule.id in ids:
            raise ValueError("duplicate rule id")
        ids.add(rule.id)
        prompts.append((rule.id, rule.prompt))
    last = transcript[-100:]
    if sum(len(x) for x in last) + sum(len(p) for _, p in prompts) > 200_000:
        return None
    try:
        request = ClassifierRequest(tuple((key, redact(prompt).text) for key, prompt in prompts),
                                    tuple(redact(entry).text for entry in last))
        reply = await asyncio.wait_for(transport(request), timeout=timeout_seconds)
        if (not isinstance(reply, ModelReply) or not isinstance(reply.json_text, str)
                or type(reply.input_tokens) is not int or reply.input_tokens < 0
                or type(reply.output_tokens) is not int or reply.output_tokens < 0):
            return None
        await asyncio.wait_for(record_usage(reply), timeout=timeout_seconds)
        if len(reply.json_text) > 4096:
            return None
        decoded = json.loads(reply.json_text, object_pairs_hook=_unique_object,
                             parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid constant")))
        if not isinstance(decoded, dict) or set(decoded) != {"outcome_id"}:
            return None
        outcome_id = decoded["outcome_id"]
        return outcome_id if isinstance(outcome_id, str) and outcome_id in ids else None
    except Exception:
        # asyncio.CancelledError is a BaseException and must propagate.
        return None
