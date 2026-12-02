"""Compile legacy DNC policy snapshots for shadow comparisons only.

The caller must provide already tenant-scoped enabled DNC policies. This does
not persist, mirror, authorize or enforce policies. It intentionally retains
the legacy behavior in which an absent agent_id considers all agent policies.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from app.telephony.dnc import normalize_phone
from app.telephony.phone import InvalidPhoneNumber


@dataclass(frozen=True)
class PolicySnapshot:
    agent_id: str | None
    config: object = field(repr=False)


@dataclass(frozen=True)
class CompiledPolicies:
    numbers: frozenset[str] = field(repr=False)
    prefixes: tuple[str, ...] = field(repr=False)

    def matches(self, normalized_phone: str) -> bool:
        return normalized_phone in self.numbers or any(normalized_phone.startswith(p) for p in self.prefixes)


def compile_policies(policies: Iterable[PolicySnapshot], *, agent_id: str | None) -> CompiledPolicies:
    """Compile exactly the current per-policy number/prefix match semantics.

    Inputs must come from trusted database snapshots; malformed values may
    raise as they do in the legacy path. Never log the returned PII-bearing
    object. Agent-specific entries must never be mirrored into tenant-global
    DNC without preserving ownership and lifecycle.
    """
    if agent_id is not None and not isinstance(agent_id, str):
        raise ValueError("agent_id must be a string or None")
    numbers: set[str] = set()
    prefixes: list[str] = []
    for policy in policies:
        if not isinstance(policy, PolicySnapshot):
            raise ValueError("typed policy snapshot required")
        if agent_id and policy.agent_id and policy.agent_id != agent_id:
            continue
        config = policy.config if isinstance(policy.config, dict) else {}
        for number in config.get("blocked_numbers") or config.get("phones") or []:
            try:
                normalized = normalize_phone(str(number))
            except InvalidPhoneNumber:
                normalized = str(number).strip()
            numbers.add(normalized)
        for prefix in config.get("blocked_prefixes") or []:
            if prefix:
                prefixes.append(str(prefix).strip())
    return CompiledPolicies(frozenset(numbers), tuple(prefixes))
