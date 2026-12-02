"""Typed compliance-provider interface with an explicitly scoped registry."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol


class CheckStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    ERROR = "error"
    UNSURE = "unsure"
    SKIPPED_UNSUPPORTED_REGION = "skipped_unsupported_region"


@dataclass(frozen=True)
class CheckContext:
    tenant_id: str
    environment_id: str
    consent_lookback_days: int = 30
    registry_region_eligible: bool | None = None
    san_reference: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, str) or not self.tenant_id.strip():
            raise ValueError("tenant_id is required")
        if not isinstance(self.environment_id, str) or not self.environment_id.strip():
            raise ValueError("environment_id is required")
        if type(self.consent_lookback_days) is not int or self.consent_lookback_days < 0:
            raise ValueError("consent_lookback_days must be a non-negative integer")
        if self.registry_region_eligible is not None and type(self.registry_region_eligible) is not bool:
            raise ValueError("registry_region_eligible must be bool or None")


@dataclass(frozen=True)
class CheckResult:
    status: CheckStatus
    reason: str = ""
    provider_ref: str | None = field(default=None, repr=False)
    raw_hash: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, CheckStatus):
            raise ValueError("status must be a CheckStatus")
        if not isinstance(self.reason, str):
            raise ValueError("reason must be a string")
        if self.status is CheckStatus.FAIL and not self.reason.strip():
            raise ValueError("a failed check must include a reason")
        if self.raw_hash is not None and (not isinstance(self.raw_hash, str) or len(self.raw_hash) != 64 or any(c not in "0123456789abcdef" for c in self.raw_hash)):
            raise ValueError("raw_hash must be a lowercase SHA-256 hex digest")


class ComplianceProvider(Protocol):
    name: str

    async def check(self, phone_e164: str, ctx: CheckContext) -> CheckResult:
        """Return a typed result; never convert a provider outage into PASS."""


class ProviderRegistry:
    """In-memory explicit dependency registry; never a global tenant cache."""

    def __init__(self) -> None:
        self._providers: dict[str, ComplianceProvider] = {}

    def register(self, check_name: str, provider: ComplianceProvider) -> None:
        if not isinstance(check_name, str) or not check_name.strip():
            raise ValueError("check name must be non-empty")
        if check_name in self._providers:
            raise ValueError(f"provider already registered for {check_name}")
        if not isinstance(getattr(provider, "name", None), str) or not provider.name.strip():
            raise ValueError("provider needs a non-empty name")
        if not callable(getattr(provider, "check", None)):
            raise ValueError("provider needs a check method")
        self._providers[check_name] = provider

    def get(self, check_name: str) -> ComplianceProvider | None:
        return self._providers.get(check_name)
