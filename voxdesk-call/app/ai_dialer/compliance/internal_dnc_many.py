"""Batch adapter over an injected, tenant-scoped DNC evaluator.

No scheduler or dispatch integration is provided. A passing screen is not
permission to call: the existing DNC gate must recheck immediately at attempt
time, with consent, authorization, billing and provider safety enforced.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Awaitable, Callable

from app.telephony.dnc import DncVerdict
from .provider import CheckContext, CheckResult, CheckStatus


_E164 = re.compile(r"\+[1-9][0-9]{7,14}\Z", re.ASCII)


class InternalDncBatchProvider:
    name = "voxdesk_internal_dnc_batch"

    def __init__(self, session: Any, evaluator: Callable[..., Awaitable[dict[str, DncVerdict]]],
                 *, agent_id: str | None = None) -> None:
        if not callable(evaluator) or (agent_id is not None and (not isinstance(agent_id, str) or not agent_id.strip())):
            raise ValueError("evaluator and valid agent scope are required")
        self._session, self._evaluator, self._agent_id = session, evaluator, agent_id

    async def check_many(self, phones: list[str], ctx: CheckContext) -> dict[str, CheckResult]:
        if not isinstance(ctx, CheckContext) or not isinstance(phones, list) or len(phones) > 10_000:
            raise ValueError("typed context and bounded phone list required")
        if any(not isinstance(p, str) or not _E164.fullmatch(p) for p in phones):
            raise ValueError("all phones must be E.164-shaped")
        try:
            tenant, env = uuid.UUID(ctx.tenant_id), uuid.UUID(ctx.environment_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ValueError("tenant and environment must be UUIDs") from exc
        distinct = list(dict.fromkeys(phones))
        if not distinct:
            return {}
        verdicts = await self._evaluator(self._session, tenant, distinct, environment_id=env, agent_id=self._agent_id)
        if not isinstance(verdicts, dict) or set(verdicts) != set(distinct):
            raise ValueError("incomplete batch DNC results")
        results = {}
        for phone in distinct:
            verdict = verdicts[phone]
            if not isinstance(verdict, DncVerdict) or type(verdict.blocked) is not bool or verdict.normalized_phone != phone:
                raise ValueError("invalid DNC verdict")
            results[phone] = (CheckResult(CheckStatus.FAIL, reason="Marked Do Not Call in VoxDesk")
                              if verdict.blocked else CheckResult(CheckStatus.PASS))
        return results
