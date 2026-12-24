"""Explicit caller-ID resolver seam using scoped, pre-authorized snapshots.

No DB query, global import-time registration, reservation or provider call is
performed. A resolver result is not authorization: dispatch must recheck pool
membership, tenant/environment, number capabilities, destination policy and
quarantine at the instant of the call, under appropriate concurrency control.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol


class CallerIdError(ValueError):
    def __init__(self, message: str, *, code: str = "NO_CALLER_ID") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class CallerIdContact:
    tenant_id: str
    environment_id: str
    campaign_id: str
    contact_id: str

    def __post_init__(self) -> None:
        if any(not isinstance(x, str) or not x.strip() for x in (self.tenant_id, self.environment_id, self.campaign_id, self.contact_id)):
            raise ValueError("all scope identifiers are required")


@dataclass(frozen=True)
class CallerIdNumber:
    id: str
    tenant_id: str
    environment_id: str
    campaign_id: str
    available: bool

    def __post_init__(self) -> None:
        if any(not isinstance(x, str) or not x.strip() for x in (self.id, self.tenant_id, self.environment_id, self.campaign_id)):
            raise ValueError("all number identifiers are required")
        if type(self.available) is not bool:
            raise ValueError("available must be boolean")


class CallerIdResolver(Protocol):
    async def choose(self, session: Any, contact: CallerIdContact) -> CallerIdNumber | None:
        """Resolve a candidate number for this exact contact scope."""


class PoolValidator(Protocol):
    def validate(self, campaign: Any) -> str | None:
        """Return the first pool problem or None."""


class DefaultCallerIdResolver:
    def __init__(self, lookup_default: Callable[[Any, CallerIdContact], Awaitable[CallerIdNumber | None]]) -> None:
        if not callable(lookup_default):
            raise ValueError("scoped default number lookup required")
        self._lookup_default = lookup_default

    async def choose(self, session: Any, contact: CallerIdContact) -> CallerIdNumber | None:
        return await self._lookup_default(session, contact)


class ResolverRegistry:
    """Dependency-injected resolver/validator pairs for explicit campaign modes."""
    def __init__(self) -> None:
        self._pairs: dict[str, tuple[CallerIdResolver, PoolValidator]] = {}

    def register(self, mode: str, resolver: CallerIdResolver, validator: PoolValidator) -> None:
        if not isinstance(mode, str) or not mode.strip() or mode in self._pairs:
            raise ValueError("mode must be nonempty and not already registered")
        if not callable(getattr(resolver, "choose", None)) or not callable(getattr(validator, "validate", None)):
            raise ValueError("resolver and pool validator are required")
        self._pairs[mode] = (resolver, validator)

    def get_resolver(self, mode: str) -> CallerIdResolver:
        try:
            return self._pairs[mode][0]
        except (KeyError, TypeError) as exc:
            raise CallerIdError("Unsupported caller-ID mode", code="CALLER_ID_MODE_UNKNOWN") from exc

    def get_validator(self, mode: str) -> PoolValidator:
        try:
            return self._pairs[mode][1]
        except (KeyError, TypeError) as exc:
            raise CallerIdError("Unsupported caller-ID mode", code="CALLER_ID_MODE_UNKNOWN") from exc

    async def choose(self, mode: str, session: Any, contact: CallerIdContact) -> CallerIdNumber:
        if not isinstance(contact, CallerIdContact):
            raise ValueError("typed contact required")
        selected = await self.get_resolver(mode).choose(session, contact)
        if selected is None:
            raise CallerIdError("No number available to call from")
        if not isinstance(selected, CallerIdNumber):
            raise CallerIdError("Invalid caller-ID resolver result", code="CALLER_ID_INVALID")
        if (selected.tenant_id, selected.environment_id, selected.campaign_id) != (contact.tenant_id, contact.environment_id, contact.campaign_id):
            raise CallerIdError("Caller-ID scope mismatch", code="CALLER_ID_SCOPE_MISMATCH")
        if not selected.available:
            raise CallerIdError("No number available to call from")
        return selected
