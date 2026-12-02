"""Offline, ordered single-contact compliance decision orchestration.

This module does not persist results or dispatch calls. The caller must apply
results, stage updates, retry scheduling and admission atomically with tenant
and environment guards. The caller is also responsible for SAN verification,
region eligibility, enforcing timeouts and ensuring unvalidated contacts are
never dialed. These primitives are not a legal-compliance certification.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import re
from typing import Mapping

from .provider import CheckContext, CheckResult, CheckStatus, ProviderRegistry


CHECK_ORDER = (
    "internal_dnc", "federal_dnc", "san_area_coverage", "state_dnc",
    "landline", "voip", "litigator", "reassigned",
)
_EXTERNAL = frozenset(CHECK_ORDER) - {"internal_dnc"}
_PHONE = re.compile(r"\+[1-9][0-9]{7,14}\Z")


class ValidationState(str, Enum):
    ENROLLED = "enrolled"
    ENROLL_FAILED = "enroll_failed"
    VALIDATING = "validating"


@dataclass(frozen=True)
class ValidationDecision:
    state: ValidationState
    reason: str | None
    retry_at: datetime | None
    observations: tuple[tuple[str, CheckStatus], ...]


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _pending(now: datetime, started: datetime, observations: list[tuple[str, CheckStatus]]) -> ValidationDecision:
    if now - started >= timedelta(hours=24):
        return ValidationDecision(ValidationState.ENROLL_FAILED, "Validation timed out", None, tuple(observations))
    return ValidationDecision(ValidationState.VALIDATING, "Provider check unavailable", now + timedelta(minutes=10), tuple(observations))


async def run_contact_checks(
    *,
    phone_e164: str,
    context: CheckContext,
    enabled: Mapping[str, bool],
    providers: ProviderRegistry,
    validation_started_at: datetime,
    now: datetime,
) -> ValidationDecision:
    """Run enabled checks in strict precedence; any missing/error blocks.

    Explicit external-provider UNSURE is treated as a passed screen per the
    spec, except internal DNC and SAN coverage remain fail-closed; this is not
    a guarantee that the contact is legally callable. Provider exceptions,
    missing adapters and ERROR remain validating; their lower-priority checks
    cannot mask an unresolved higher-priority result. A provider may report a
    region skip only for an external check when the caller has established
    `registry_region_eligible=False`. The caller must separately determine
    US-only versus US/CA check applicability and verify the tenant's SAN.
    """
    if not isinstance(phone_e164, str) or not _PHONE.fullmatch(phone_e164):
        raise ValueError("phone_e164 must have E.164 shape")
    if not isinstance(context, CheckContext) or not isinstance(providers, ProviderRegistry):
        raise ValueError("typed context and provider registry are required")
    if not isinstance(enabled, Mapping) or any(key not in CHECK_ORDER or type(value) is not bool for key, value in enabled.items()):
        raise ValueError("enabled contains an unknown check or non-boolean value")
    if (enabled.get("federal_dnc", False) or enabled.get("state_dnc", False)) and not enabled.get("san_area_coverage", False):
        raise ValueError("federal/state checks require an enabled SAN coverage check")
    now_utc = _aware(now, "now")
    started_utc = _aware(validation_started_at, "validation_started_at")
    if started_utc > now_utc:
        raise ValueError("validation start cannot be in the future")
    observations: list[tuple[str, CheckStatus]] = []
    if now_utc - started_utc >= timedelta(hours=24):
        return ValidationDecision(ValidationState.ENROLL_FAILED, "Validation timed out", None, ())
    for check_name in CHECK_ORDER:
        if not enabled.get(check_name, False):
            continue
        provider = providers.get(check_name)
        if provider is None:
            observations.append((check_name, CheckStatus.ERROR))
            return _pending(now_utc, started_utc, observations)
        try:
            result = await provider.check(phone_e164, context)
        except Exception:
            observations.append((check_name, CheckStatus.ERROR))
            return _pending(now_utc, started_utc, observations)
        if not isinstance(result, CheckResult):
            observations.append((check_name, CheckStatus.ERROR))
            return _pending(now_utc, started_utc, observations)
        observations.append((check_name, result.status))
        if result.status is CheckStatus.FAIL:
            return ValidationDecision(ValidationState.ENROLL_FAILED, result.reason, None, tuple(observations))
        if result.status is CheckStatus.ERROR:
            return _pending(now_utc, started_utc, observations)
        if result.status is CheckStatus.UNSURE and check_name in ("internal_dnc", "san_area_coverage"):
            return _pending(now_utc, started_utc, observations)
        if result.status is CheckStatus.SKIPPED_UNSUPPORTED_REGION:
            if check_name not in _EXTERNAL or context.registry_region_eligible is not False:
                return _pending(now_utc, started_utc, observations)
    return ValidationDecision(ValidationState.ENROLLED, None, None, tuple(observations))
