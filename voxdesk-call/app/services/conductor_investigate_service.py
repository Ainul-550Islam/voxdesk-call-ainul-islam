"""Bounded, tenant-and-environment-scoped call investigation preview.

This service neither authorizes its caller nor writes a Conductor proposal.
Callers must authorize tenant, environment and call-read access. Optional model
claims have verified *citations*, not verified truth. Only pseudonymous call IDs
and coarse labels reach a supplied model; no transcript, phone or summary is
passed. No external model is configured by this module.
"""
from __future__ import annotations

import re
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import BadRequestError
from app.db.models import Call
from app.gdpr.redact import redact
from app.services.conductor_evidence_service import validate_and_resolve_evidence

MAX_CALLS = 100
MAX_CLAIMS = 10
MAX_CITATIONS_PER_CLAIM = 50


@dataclass(frozen=True)
class CallFilter:
    tenant_id: uuid.UUID
    environment_id: uuid.UUID
    agent_id: uuid.UUID | None = None
    start: datetime | None = None
    end: datetime | None = None
    intent: str | None = None
    disconnection_reason: str | None = None
    limit: int = 50


def _validate(filters: CallFilter) -> None:
    if not isinstance(filters.tenant_id, uuid.UUID) or not isinstance(filters.environment_id, uuid.UUID):
        raise BadRequestError("Tenant and environment are required")
    if filters.agent_id is not None and not isinstance(filters.agent_id, uuid.UUID):
        raise BadRequestError("Invalid agent ID")
    if type(filters.limit) is not int or not 1 <= filters.limit <= MAX_CALLS:
        raise BadRequestError("Invalid call limit")
    for value in (filters.start, filters.end):
        if value is not None and (not isinstance(value, datetime) or value.utcoffset() is None):
            raise BadRequestError("Dates must include a timezone")
    if filters.start and filters.end and filters.start >= filters.end:
        raise BadRequestError("Start must precede end")
    for value in (filters.intent, filters.disconnection_reason):
        if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > 120):
            raise BadRequestError("Invalid call filter")


def _category(reason: str | None) -> str:
    value = (reason or "").strip().lower().replace("-", "_")
    if not value:
        return "no_recorded_failure_reason"
    if value in {"busy", "no_answer", "voicemail", "timeout", "failed", "cancelled"}:
        return value
    return "other_recorded_failure"


def _model_claims(raw: Any, selected: set[str]) -> list[dict[str, Any]]:
    if not isinstance(raw, dict) or set(raw) != {"claims"} or not isinstance(raw["claims"], list) or len(raw["claims"]) > MAX_CLAIMS:
        raise BadRequestError("Invalid model report")
    claims: list[dict[str, Any]] = []
    for item in raw["claims"]:
        if not isinstance(item, dict) or set(item) != {"text", "call_ids"}:
            raise BadRequestError("Invalid model claim")
        text, ids = item["text"], item["call_ids"]
        if (not isinstance(text, str) or not text.strip() or len(text) > 500
                or re.search(r"(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", text)):
            raise BadRequestError("Invalid model claim text")
        if not isinstance(ids, list) or not 1 <= len(ids) <= MAX_CITATIONS_PER_CLAIM:
            raise BadRequestError("Each model claim must cite selected calls")
        if any(not isinstance(v, str) or v not in selected for v in ids) or len(set(ids)) != len(ids):
            raise BadRequestError("Model cited a call outside the selected set")
        claims.append({"text": redact(text.strip()).text, "call_ids": list(ids), "truth_verified": False})
    return claims


async def investigate_calls(
    session: AsyncSession,
    filters: CallFilter,
    *,
    summarizer: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Return observed categorical clusters and optionally unverified model claims.

    Dates use inclusive start and exclusive end. `truncated` means at least one
    more matching row exists; counts describe only the returned sample. Evidence
    verification checks actual tenant ownership, not whether a model claim is
    supported. Reads may see concurrent changes across statements. The caller is
    responsible for session/RLS and permission scope.
    """
    _validate(filters)
    stmt = select(Call.id, Call.failure_reason).where(
        Call.tenant_id == filters.tenant_id, Call.environment_id == filters.environment_id
    )
    if filters.agent_id is not None:
        stmt = stmt.where(Call.agent_id == filters.agent_id)
    if filters.start is not None:
        stmt = stmt.where(Call.started_at >= filters.start.astimezone(timezone.utc))
    if filters.end is not None:
        stmt = stmt.where(Call.started_at < filters.end.astimezone(timezone.utc))
    if filters.intent is not None:
        stmt = stmt.where(Call.intent == filters.intent.strip())
    if filters.disconnection_reason is not None:
        stmt = stmt.where(Call.failure_reason == filters.disconnection_reason.strip())
    rows = (await session.execute(stmt.order_by(Call.started_at.desc(), Call.id.desc()).limit(filters.limit + 1))).all()
    truncated = len(rows) > filters.limit
    rows = rows[: filters.limit]
    groups: dict[str, list[str]] = defaultdict(list)
    model_items: list[dict[str, str]] = []
    for call_id, reason in rows:
        category = _category(reason)
        call_text = str(call_id)
        groups[category].append(call_text)
        model_items.append({"call_id": call_text, "category": category})
    selected = {item["call_id"] for item in model_items}
    model_claims: list[dict[str, Any]] = []
    if summarizer is not None and rows:
        response = await summarizer({"calls": model_items})
        model_claims = _model_claims(response, selected)
    cited = {cid for claim in model_claims for cid in claim["call_ids"]}
    if cited:
        scoped_ids = set((await session.execute(select(Call.id).where(
            Call.id.in_([uuid.UUID(cid) for cid in cited]), Call.tenant_id == filters.tenant_id,
            Call.environment_id == filters.environment_id,
        ))).scalars().all())
        if {str(item) for item in scoped_ids} != cited:
            raise BadRequestError("Cited calls are no longer in scope")
    for call_id in sorted(cited):
        await validate_and_resolve_evidence(session, tenant_id=filters.tenant_id, source_type="call", source_id=call_id)
    clusters = [
        {"category": category, "count": len(ids), "call_ids": ids}
        for category, ids in sorted(groups.items())
    ]
    return {"sample_count": len(rows), "truncated": truncated, "clusters": clusters,
            "model_claims": model_claims, "model_claim_truth_verified": False,
            "model_input_contains_call_ids": bool(summarizer and rows)}
