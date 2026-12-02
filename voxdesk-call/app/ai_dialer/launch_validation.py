"""Pure launch preflight using caller-supplied, trusted snapshots.

A None result is not authorization. The real launch transaction must lock the
campaign, load tenant-scoped data and authoritative agent/number/provider/SAN
and billing state, check DNC and legal requirements, preserve consent evidence,
and prevent races. This module does no I/O, holds no locks and launches nothing.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Mapping
from zoneinfo import ZoneInfo

from .calling_window import CallingWindow
from .outcomes import OutcomeConfigurationError, OutcomeRule, _validate_rules
from .sequence_model import Sequence, validate_graph


@dataclass(frozen=True)
class AgentSnapshot:
    channel: str
    transfer_only: bool
    ai_speaks_first: bool = False


@dataclass(frozen=True)
class LaunchInput:
    sequence: Sequence
    agents: Mapping[str, AgentSnapshot]
    outcome_rules: Mapping[str, OutcomeRule]
    calling_window: CallingWindow
    timezone: ZoneInfo
    consent_confirmed: bool
    billing_allowed: bool
    identity_verified: bool
    registry_checks_enabled: bool
    san_verified: bool
    now: datetime
    scheduled_at: datetime | None = None


@dataclass(frozen=True)
class LaunchIssue:
    code: str
    message: str


def _aware(value: datetime) -> bool:
    return isinstance(value, datetime) and value.tzinfo is not None and value.utcoffset() is not None


def validate_ready(candidate: LaunchInput, *, pool_validator: Callable[[], str | None]) -> LaunchIssue | None:
    """Return the first detected issue, in this module's documented order.

    Agent existence/channel, graph, conditions, window, pool, consent, billing,
    identity, SAN and schedule checks are included. Other product, security,
    capacity, consent and regulatory checks must be performed separately.
    The first-problem order here is a draft contract, not proven API parity.
    """
    if not isinstance(candidate, LaunchInput) or not callable(pool_validator):
        raise ValueError("typed launch input and explicit pool validator required")
    if not isinstance(candidate.sequence, Sequence) or not isinstance(candidate.agents, Mapping) or not isinstance(candidate.outcome_rules, Mapping):
        raise ValueError("invalid sequence, agent or outcome snapshots")
    for flag in (candidate.consent_confirmed, candidate.billing_allowed, candidate.identity_verified,
                 candidate.registry_checks_enabled, candidate.san_verified):
        if type(flag) is not bool:
            raise ValueError("launch flags must be boolean")
    if not _aware(candidate.now) or (candidate.scheduled_at is not None and not _aware(candidate.scheduled_at)):
        raise ValueError("launch timestamps must be timezone-aware")
    for node in candidate.sequence.nodes:
        if not node.agent_id:
            return LaunchIssue("agent_missing", f'Node "{node.name}" needs an agent')
        agent = candidate.agents.get(node.agent_id)
        if not isinstance(agent, AgentSnapshot):
            return LaunchIssue("agent_missing", f'Node "{node.name}" agent was not found')
        if type(agent.transfer_only) is not bool or type(agent.ai_speaks_first) is not bool:
            raise ValueError("agent flags must be booleans")
        if agent.transfer_only:
            return LaunchIssue("transfer_only_agent", f'Node "{node.name}" cannot use a transfer-only agent')
        if agent.channel != node.channel:
            return LaunchIssue("agent_channel", f'Node "{node.name}" agent channel does not match')
        if node.channel == "sms" and not agent.ai_speaks_first:
            return LaunchIssue("sms_agent_speaks_first", f'Node "{node.name}" SMS agent must speak first')
    graph_issues = validate_graph(candidate.sequence)
    if graph_issues:
        return LaunchIssue(graph_issues[0].code, graph_issues[0].message)
    outcomes = list(candidate.sequence.global_outcomes)
    for node in candidate.sequence.nodes:
        outcomes.extend(node.outcomes)
    configured: list[OutcomeRule] = []
    seen: set[str] = set()
    for outcome in outcomes:
        if outcome.condition_kind == "builtin":
            continue
        if outcome.key in seen:
            return LaunchIssue("outcome_duplicate", "Outcome identifiers must be unique")
        seen.add(outcome.key)
        rule = candidate.outcome_rules.get(outcome.key)
        if not isinstance(rule, OutcomeRule) or rule.id != outcome.key or rule.kind != outcome.condition_kind:
            return LaunchIssue("outcome_condition", f'Outcome "{outcome.name}" needs a valid condition')
        configured.append(rule)
    try:
        _validate_rules(configured)
    except OutcomeConfigurationError as exc:
        return LaunchIssue("outcome_condition", str(exc))
    if not isinstance(candidate.calling_window, CallingWindow) or not isinstance(candidate.timezone, ZoneInfo):
        return LaunchIssue("calling_window", "A valid calling window and timezone are required")
    pool_issue = pool_validator()
    if pool_issue is not None:
        if not isinstance(pool_issue, str) or not pool_issue.strip():
            raise ValueError("pool validator must return a nonempty string or None")
        return LaunchIssue("number_pool", pool_issue)
    if not candidate.consent_confirmed:
        return LaunchIssue("consent_missing", "Confirm consent before launch")
    if not candidate.billing_allowed:
        return LaunchIssue("billing_blocked", "Outbound billing does not allow launch")
    if not candidate.identity_verified:
        return LaunchIssue("identity_unverified", "Identity verification is required")
    if candidate.registry_checks_enabled and not candidate.san_verified:
        return LaunchIssue("san_unverified", "An FTC-verified SAN is required")
    if candidate.scheduled_at is not None:
        if candidate.scheduled_at.astimezone(timezone.utc) < candidate.now.astimezone(timezone.utc) + timedelta(minutes=5):
            return LaunchIssue("schedule_too_soon", "Scheduled launch must be at least five minutes away")
    return None
