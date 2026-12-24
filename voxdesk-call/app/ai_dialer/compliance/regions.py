"""Phone-region classification using the pinned libphonenumber dependency.

Number allocation and legal applicability change; this classification is not
proof of ownership, location, consent or regulatory compliance. Ambiguous or
invalid input is never classified as US/Canada.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

import phonenumbers
from phonenumbers import timezone as phone_timezone


_E164 = re.compile(r"\+[1-9][0-9]{7,14}\Z")


@dataclass(frozen=True)
class PhoneRegion:
    valid: bool
    country: str | None
    nanp_us_ca_screen_eligible: bool
    us_registry_eligible: bool
    timezones: tuple[str, ...]


def classify_phone(phone_e164: str) -> PhoneRegion:
    """Classify a strict E.164 number; return all known zones, never guess one."""
    invalid = PhoneRegion(False, None, False, False, ())
    if not isinstance(phone_e164, str) or not _E164.fullmatch(phone_e164):
        return invalid
    try:
        number = phonenumbers.parse(phone_e164, None)
    except phonenumbers.NumberParseException:
        return invalid
    if not phonenumbers.is_valid_number(number):
        return invalid
    country = phonenumbers.region_code_for_number(number)
    eligible = number.country_code == 1 and country in ("US", "CA")
    zones = tuple(sorted({zone for zone in phone_timezone.time_zones_for_number(number)
                          if zone and zone != "Etc/Unknown"})) if eligible else ()
    return PhoneRegion(True, country, eligible, eligible and country == "US", zones)
