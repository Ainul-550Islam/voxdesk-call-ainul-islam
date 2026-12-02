"""Reassigned-number adapter around an injected, reviewed transport.

No FCC endpoint is supplied here. The operator must configure an authorized
provider, privacy controls, deadlines, cost accounting and durable snapshots.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Awaitable, Callable

from .provider import CheckContext, CheckResult, CheckStatus
from .regions import classify_phone


class ReassignedNumberProvider:
    def __init__(
        self,
        name: str,
        transport: Callable[[str, date, CheckContext], Awaitable[CheckResult]],
        *,
        today: Callable[[], date],
    ) -> None:
        if not isinstance(name, str) or not name.strip() or not callable(transport) or not callable(today):
            raise ValueError("provider name, transport and date source are required")
        self.name, self._transport, self._today = name, transport, today

    async def check(self, phone_e164: str, ctx: CheckContext) -> CheckResult:
        if not isinstance(ctx, CheckContext):
            raise ValueError("typed context required")
        region = classify_phone(phone_e164)
        if not region.valid:
            return CheckResult(CheckStatus.ERROR, reason="Invalid phone number")
        if ctx.registry_region_eligible is None or ctx.registry_region_eligible != region.nanp_us_ca_screen_eligible:
            return CheckResult(CheckStatus.ERROR, reason="Region eligibility is not established")
        if not region.nanp_us_ca_screen_eligible:
            return CheckResult(CheckStatus.SKIPPED_UNSUPPORTED_REGION, reason="Unsupported region")
        current = self._today()
        if type(current) is not date:
            raise ValueError("date source must return a date")
        consent_date = current - timedelta(days=ctx.consent_lookback_days)
        result = await self._transport(phone_e164, consent_date, ctx)
        if not isinstance(result, CheckResult):
            return CheckResult(CheckStatus.ERROR, reason="Invalid provider result")
        if result.status is CheckStatus.FAIL:
            return CheckResult(CheckStatus.FAIL, reason="Reassigned number", provider_ref=result.provider_ref, raw_hash=result.raw_hash)
        if result.status is CheckStatus.SKIPPED_UNSUPPORTED_REGION:
            return CheckResult(CheckStatus.ERROR, reason="Provider reported an unexpected region skip")
        return result
