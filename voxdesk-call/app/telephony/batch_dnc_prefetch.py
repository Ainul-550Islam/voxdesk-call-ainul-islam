"""Strictly validate precomputed DNC results before recipient creation.

Batch screening is only a snapshot. It never authorizes dispatch or replaces
immediate DNC/consent rechecks, tenant/RLS verification, transaction handling,
provider safety or billing. The transitional evaluator still performs scans.
"""
from __future__ import annotations

import uuid
from typing import Any, Awaitable, Callable

from app.telephony import dnc


async def prefetch_dnc(session: Any, *, tenant_id: uuid.UUID, environment_id: uuid.UUID | None,
                       agent_id: str | None, phones: list[str], enabled: bool,
                       evaluator: Callable[..., Awaitable[dict[str, dnc.DncVerdict]]] | None = None) -> dict[str, dnc.DncVerdict]:
    """Reject missing, inconsistent, wrongly keyed or malformed provider results."""
    if not isinstance(tenant_id, uuid.UUID) or (environment_id is not None and not isinstance(environment_id, uuid.UUID)):
        raise ValueError("tenant/environment scope invalid")
    if type(enabled) is not bool or not isinstance(phones, list) or len(phones) > 5000:
        raise ValueError("invalid DNC settings or batch")
    if any(not isinstance(phone, str) or not phone for phone in phones) or len(set(phones)) != len(phones):
        raise ValueError("phones must be unique nonempty normalized strings")
    if agent_id is not None and not isinstance(agent_id, str):
        raise ValueError("agent ID must be text or None")
    if not enabled or not phones:
        return {}
    fn = evaluator if evaluator is not None else dnc.evaluate_dnc_many
    if not callable(fn):
        raise ValueError("DNC evaluator is required")
    verdicts = await fn(session, tenant_id, phones, environment_id=environment_id, agent_id=agent_id)
    if not isinstance(verdicts, dict) or set(verdicts) != set(phones):
        raise ValueError("incomplete or unexpected DNC results")
    for phone, verdict in verdicts.items():
        if (not isinstance(verdict, dnc.DncVerdict) or type(verdict.blocked) is not bool
                or verdict.normalized_phone != phone
                or verdict.blocked != (verdict.reason is not None)
                or (verdict.reason is not None and (not isinstance(verdict.reason, str) or not verdict.reason))):
            raise ValueError("invalid DNC result")
    return verdicts
