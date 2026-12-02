"""Normalize/deduplicate recipients before any recipient rows are created.

No database locks, capacity reservations or tenant authorization are provided.
The calling route must enforce its own request/batch limits and transactional
isolation. The normalizer and recipient objects are trusted service inputs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Generic, Iterable, TypeVar


T = TypeVar("T")


class DuplicateRecipient(ValueError):
    def __init__(self, phone: str) -> None:
        super().__init__("duplicate recipient")
        self.phone = phone  # PII: avoid logging exceptions or object attributes.


@dataclass(frozen=True)
class IngestPlan(Generic[T]):
    accepted: tuple[tuple[str, T], ...] = field(repr=False)
    all_phones: frozenset[str] = field(repr=False)
    skipped: int


def plan_recipients(recipients: Iterable[T], *, existing_phones: frozenset[str], skip_duplicates: bool,
                    phone_of: Callable[[T], str], normalize: Callable[[str], str]) -> IngestPlan[T]:
    if not isinstance(existing_phones, frozenset) or any(not isinstance(p, str) for p in existing_phones):
        raise ValueError("existing phones must be a frozenset of strings")
    if type(skip_duplicates) is not bool or not callable(phone_of) or not callable(normalize):
        raise ValueError("invalid planning arguments")
    seen = set(existing_phones)
    accepted: list[tuple[str, T]] = []
    skipped = 0
    for recipient in recipients:
        phone = normalize(phone_of(recipient))
        if not isinstance(phone, str) or not phone:
            raise ValueError("normalizer returned an invalid phone")
        if phone in seen:
            if not skip_duplicates:
                raise DuplicateRecipient(phone)
            skipped += 1
            continue
        seen.add(phone)
        accepted.append((phone, recipient))
    return IngestPlan(tuple(accepted), frozenset(seen), skipped)
