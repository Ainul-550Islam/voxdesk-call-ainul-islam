"""Aggregate-only comparison of shadow observations with legacy DNC results.

Never log input mappings: their keys are phone numbers. Even zero mismatches in
a sample is not proof of complete backfill, RLS coverage, writer consistency or
provider safety. This module never grants permission to dial.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from app.telephony.dnc import DncVerdict
from app.telephony.dnc_indexed_shadow import ShadowObservation


@dataclass(frozen=True)
class ShadowComparison:
    compared: int
    false_negatives: int
    false_positives: int
    component_mismatches: int
    cutover_authorized: bool = False


def compare_shadow(legacy: Mapping[str, DncVerdict], shadow: Mapping[str, ShadowObservation]) -> ShadowComparison:
    """Require identical keys, compare booleans, and return no PII or details."""
    if not isinstance(legacy, Mapping) or not isinstance(shadow, Mapping) or set(legacy) != set(shadow):
        raise ValueError("legacy and shadow phone sets must match")
    false_negatives = false_positives = mismatch = 0
    for phone, expected in legacy.items():
        observed = shadow[phone]
        if not isinstance(expected, DncVerdict) or not isinstance(observed, ShadowObservation):
            raise ValueError("typed legacy and shadow results required")
        if expected.normalized_phone != phone or observed.phone != phone:
            raise ValueError("result identity mismatch")
        if expected.blocked and not observed.observed_block:
            false_negatives += 1
        elif not expected.blocked and observed.observed_block:
            false_positives += 1
        if (bool(expected.dnc_entry), expected.lead_dnc, expected.consent_denied, expected.policy_blocked) != (
            observed.dnc_entry, observed.lead_dnc, observed.consent_denied, observed.policy_blocked
        ):
            mismatch += 1
    return ShadowComparison(len(legacy), false_negatives, false_positives, mismatch)
