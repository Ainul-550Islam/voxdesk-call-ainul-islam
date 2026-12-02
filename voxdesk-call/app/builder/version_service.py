"""Read-only named-draft merge preview, scoped to an agent and tenant.

Uses the existing immutable version snapshot as the caller-selected base and
AgentDraft.config as each side. Flow is part of that config, so it is merged
in the same path namespace. This module never persists or publishes a result.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any, Mapping
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.component_models import AgentDraft
from app.db.models import Agent, AgentVersion
from app.services.agent_version_merge_service import MergeError, apply_resolutions, merge_three_way


class DraftMergeNotFound(LookupError):
    """One or more requested scoped records are not visible."""


class DraftMergeStale(ValueError):
    """The snapshots changed since the preview used to choose resolutions."""


class DraftMergeInputError(ValueError):
    """The merge input or conflict selections are invalid."""


def _preview_token(*, tenant_id: UUID, agent_id: UUID, base_version: int,
                   ours_id: UUID, theirs_id: UUID, base: dict[str, Any],
                   ours: dict[str, Any], theirs: dict[str, Any]) -> str:
    envelope = {"format": "voxdesk-draft-merge-preview-v1", "tenant_id": str(tenant_id),
                "agent_id": str(agent_id), "base_version": base_version,
                "ours_id": str(ours_id), "theirs_id": str(theirs_id),
                "base": base, "ours": ours, "theirs": theirs}
    try:
        raw = json.dumps(envelope, sort_keys=True, ensure_ascii=True,
                         separators=(",", ":"), allow_nan=False).encode("ascii")
    except (TypeError, ValueError, RecursionError) as exc:
        raise DraftMergeInputError("Snapshots must contain finite JSON data") from exc
    return hashlib.sha256(raw).hexdigest()


async def preview_draft_merge(
    session: AsyncSession, *, tenant_id: UUID, agent_id: UUID,
    base_version: int, ours_draft_id: UUID, theirs_draft_id: UUID,
    bound_environment_id: UUID | None = None,
    resolutions: Mapping[str, str] | None = None,
    expected_preview_token: str | None = None,
) -> dict[str, Any]:
    """Return a proposal with conflicts; resolutions require a matching preview token.

    The token detects changed inputs, not authorization, a database snapshot,
    ancestry, an approval, or a write lock. The caller owns the transaction.
    """
    if isinstance(base_version, bool) or not isinstance(base_version, int) or base_version < 1:
        raise DraftMergeInputError("base_version must be a positive integer")
    if ours_draft_id == theirs_draft_id:
        raise DraftMergeInputError("ours and theirs must be different drafts")
    requested = dict(resolutions or {})
    if len(requested) > 500 or any(not isinstance(k, str) or v not in ("ours", "theirs") for k, v in requested.items()):
        raise DraftMergeInputError("invalid conflict resolutions")
    if expected_preview_token is not None and (not isinstance(expected_preview_token, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_preview_token)):
        raise DraftMergeInputError("invalid expected_preview_token")
    if requested and not expected_preview_token:
        raise DraftMergeInputError("resolutions require expected_preview_token")

    predicates = [Agent.id == agent_id, Agent.tenant_id == tenant_id,
                  Agent.deleted_at.is_(None), Agent.archived_at.is_(None)]
    if bound_environment_id is not None:
        predicates.append(Agent.environment_id == bound_environment_id)
    agent = (await session.execute(select(Agent.id).where(*predicates))).scalar_one_or_none()
    if agent is None:
        raise DraftMergeNotFound("Agent, version or draft not found")

    base = (await session.execute(select(AgentVersion.config_snapshot).where(
        AgentVersion.tenant_id == tenant_id, AgentVersion.agent_id == agent_id,
        AgentVersion.version_number == base_version))).scalar_one_or_none()
    rows = (await session.execute(select(AgentDraft.id, AgentDraft.config).where(
        AgentDraft.tenant_id == tenant_id, AgentDraft.agent_id == agent_id,
        AgentDraft.id.in_((ours_draft_id, theirs_draft_id))))).all()
    drafts = {row.id: row.config for row in rows}
    if base is None or ours_draft_id not in drafts or theirs_draft_id not in drafts:
        raise DraftMergeNotFound("Agent, version or draft not found")
    ours, theirs = drafts[ours_draft_id], drafts[theirs_draft_id]
    if not all(isinstance(x, dict) for x in (base, ours, theirs)):
        raise DraftMergeInputError("Snapshots must be JSON objects")
    try:
        result = merge_three_way(base, ours, theirs, strategy="manual")
    except MergeError as exc:
        raise DraftMergeInputError("Snapshots must contain finite JSON data") from exc
    token = _preview_token(tenant_id=tenant_id, agent_id=agent_id, base_version=base_version,
                           ours_id=ours_draft_id, theirs_id=theirs_draft_id,
                           base=base, ours=ours, theirs=theirs)
    if expected_preview_token is not None and not hmac.compare_digest(token, expected_preview_token):
        raise DraftMergeStale("Preview inputs changed; request a new preview")
    conflict_paths = {c.path for c in result.conflicts}
    if not set(requested).issubset(conflict_paths):
        raise DraftMergeInputError("A resolution does not match a current conflict")
    resolved = apply_resolutions(result, requested)
    return {"agent_id": str(agent_id), "base_version": base_version,
            "ours_draft_id": str(ours_draft_id), "theirs_draft_id": str(theirs_draft_id),
            "preview_token": token, "resolutions_applied": requested,
            "persisted": False, **resolved.as_dict()}
