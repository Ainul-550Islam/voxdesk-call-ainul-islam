"""Line-type decision adapter with an injected lookup transport.

The transport must be a reviewed provider integration with authorization,
privacy, timeout, cost accounting and jurisdiction handling. This module does
not implement a Twilio or Telnyx endpoint and makes no network call by itself.
"""
from __future__ import annotations

from enum import Enum
import re
from typing import Awaitable, Callable

from .provider import CheckContext, CheckResult, CheckStatus


_E164 = re.compile(r"\+[1-9][0-9]{7,14}\Z")


class LineType(str, Enum):
    MOBILE = "mobile"
    LANDLINE = "landline"
    VOIP = "voip"
    UNKNOWN = "unknown"


class LineTypeProvider:
    def __init__(self, name: str, lookup: Callable[[str, CheckContext], Awaitable[LineType]], *, blocked_type: LineType):
        if not isinstance(name, str) or not name.strip() or not callable(lookup):
            raise ValueError("provider name and lookup are required")
        if blocked_type not in (LineType.LANDLINE, LineType.VOIP) or not isinstance(blocked_type, LineType):
            raise ValueError("only landline or VoIP can be blocked")
        self.name = name
        self._lookup = lookup
        self._blocked_type = blocked_type

    async def check(self, phone_e164: str, ctx: CheckContext) -> CheckResult:
        if not isinstance(phone_e164, str) or not _E164.fullmatch(phone_e164) or not isinstance(ctx, CheckContext):
            raise ValueError("a valid-shaped phone and typed context are required")
        line_type = await self._lookup(phone_e164, ctx)
        if not isinstance(line_type, LineType):
            return CheckResult(CheckStatus.ERROR, reason="Invalid line-type response")
        if line_type is LineType.UNKNOWN:
            return CheckResult(CheckStatus.UNSURE, reason="Line type not determined")
        if line_type is self._blocked_type:
            return CheckResult(CheckStatus.FAIL, reason=f"Blocked line type: {line_type.value}")
        return CheckResult(CheckStatus.PASS)
