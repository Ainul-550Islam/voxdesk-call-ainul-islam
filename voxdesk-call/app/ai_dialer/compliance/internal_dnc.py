"""Adapter for the existing single-number DNC evaluator.

This adapter does not replace the required batched/indexed PART 22 work. The
session and evaluator must be provided by a trusted, tenant-scoped service;
a successful local DNC check does not authorize a call.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Awaitable, Callable

from .provider import CheckContext, CheckResult, CheckStatus


_E164 = re.compile(r"\+[1-9][0-9]{7,14}\Z")


class InternalDncProvider:
    name = "voxdesk_internal_dnc"

    def __init__(
        self,
        session: Any,
        evaluator: Callable[..., Awaitable[Any]],
        *,
        agent_id: str | None = None,
    ) -> None:
        if not callable(evaluator):
            raise ValueError("an async DNC evaluator is required")
        if agent_id is not None and (not isinstance(agent_id, str) or not agent_id.strip()):
            raise ValueError("agent_id must be non-empty or None")
        self._session = session
        self._evaluator = evaluator
        self._agent_id = agent_id

    async def check(self, phone_e164: str, ctx: CheckContext) -> CheckResult:
        if not isinstance(ctx, CheckContext):
            raise ValueError("typed context required")
        if not isinstance(phone_e164, str) or not _E164.fullmatch(phone_e164):
            raise ValueError("phone must have E.164 shape")
        try:
            tenant_id = uuid.UUID(ctx.tenant_id)
            environment_id = uuid.UUID(ctx.environment_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("tenant and environment must be UUIDs") from exc
        verdict = await self._evaluator(
            self._session, tenant_id, phone_e164,
            environment_id=environment_id, agent_id=self._agent_id,
        )
        blocked = getattr(verdict, "blocked", None)
        if type(blocked) is not bool:
            return CheckResult(CheckStatus.ERROR, reason="Invalid DNC evaluator result")
        if blocked:
            return CheckResult(CheckStatus.FAIL, reason="Marked Do Not Call in VoxDesk")
        return CheckResult(CheckStatus.PASS)
