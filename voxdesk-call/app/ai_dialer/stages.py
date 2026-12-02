"""Pure campaign and contact lifecycle transitions for AI Dialer.

This module checks only the lifecycle graph. Callers must separately enforce
ownership, authorization, optimistic concurrency, campaign type, launch
validation, billing, compliance, and provider-side safety. In particular, an
``auto_enroll`` campaign must not be completed merely because its current
contacts are terminal. A paused scheduled campaign must retain and respect its
original start time when resumed; this graph cannot enforce that requirement.
A successful transition does not perform any I/O.

The graph is intentionally conservative where the specification leaves a state
edge ambiguous. In particular, it does not invent a return from ``launching``
to ``draft`` or a direct ``scheduled`` to ``completed`` transition. Any product
change to the graph should be reviewed and tested before integration.
"""
from __future__ import annotations

from enum import Enum
from types import MappingProxyType
from typing import Mapping, TypeVar


class CampaignStatus(str, Enum):
    DRAFT = "draft"
    LAUNCHING = "launching"
    SCHEDULED = "scheduled"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"
    COMPLETED = "completed"


class ContactStage(str, Enum):
    VALIDATING = "validating"
    ENROLLED = "enrolled"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    ENROLL_FAILED = "enroll_failed"
    STOPPED = "stopped"
    FAILED = "failed"


class InvalidTransition(ValueError):
    """Raised for an invalid, cross-domain, or ambiguous state transition."""


CAMPAIGN_TRANSITIONS: Mapping[CampaignStatus, frozenset[CampaignStatus]] = MappingProxyType({
    CampaignStatus.DRAFT: frozenset({CampaignStatus.LAUNCHING}),
    CampaignStatus.LAUNCHING: frozenset({
        CampaignStatus.SCHEDULED,
        CampaignStatus.RUNNING,
        CampaignStatus.STOPPED,
    }),
    CampaignStatus.SCHEDULED: frozenset({
        CampaignStatus.RUNNING,
        CampaignStatus.PAUSED,
        CampaignStatus.STOPPED,
    }),
    CampaignStatus.RUNNING: frozenset({
        CampaignStatus.PAUSED,
        CampaignStatus.STOPPED,
        CampaignStatus.COMPLETED,
    }),
    CampaignStatus.PAUSED: frozenset({
        CampaignStatus.RUNNING,
        CampaignStatus.STOPPED,
        CampaignStatus.COMPLETED,
    }),
    CampaignStatus.STOPPED: frozenset(),
    CampaignStatus.COMPLETED: frozenset(),
})

CONTACT_TRANSITIONS: Mapping[ContactStage, frozenset[ContactStage]] = MappingProxyType({
    ContactStage.VALIDATING: frozenset({
        ContactStage.ENROLLED,
        ContactStage.ENROLL_FAILED,
        ContactStage.STOPPED,
        ContactStage.FAILED,
    }),
    ContactStage.ENROLLED: frozenset({
        ContactStage.IN_PROGRESS,
        ContactStage.STOPPED,
        ContactStage.FAILED,
    }),
    ContactStage.IN_PROGRESS: frozenset({
        ContactStage.ENROLLED,
        ContactStage.COMPLETED,
        ContactStage.STOPPED,
        ContactStage.FAILED,
    }),
    ContactStage.COMPLETED: frozenset(),
    ContactStage.ENROLL_FAILED: frozenset(),
    ContactStage.STOPPED: frozenset(),
    ContactStage.FAILED: frozenset(),
})

# Typed mappings are kept separate because the two enums deliberately share
# string values such as "stopped" and "completed". A merged dictionary of
# str-enum keys would collapse equal values and lose the lifecycle domain.
ALLOWED_TRANSITIONS = MappingProxyType({
    CampaignStatus: CAMPAIGN_TRANSITIONS,
    ContactStage: CONTACT_TRANSITIONS,
})

StateT = TypeVar("StateT", CampaignStatus, ContactStage)


def transition(current: StateT, target: StateT) -> StateT:
    """Return a legal target or raise InvalidTransition; never mutate state.

    Both arguments must be members of the same lifecycle enum. Raw strings are
    rejected because e.g. ``stopped`` exists in both domains. Repeated
    transitions, including terminal self-transitions, are rejected rather than
    being silently treated as idempotent; request idempotency belongs in the
    service and persistence layers.
    """
    domain = type(current)
    if domain not in ALLOWED_TRANSITIONS or type(target) is not domain:
        raise InvalidTransition("current and target must be members of the same lifecycle enum")
    if target not in ALLOWED_TRANSITIONS[domain][current]:
        raise InvalidTransition(
            f"illegal {domain.__name__} transition: {current.value} -> {target.value}"
        )
    return target
