"""Auto-enrollment intake decision, not a durable admission mechanism.

Use only as a proposal. The service must lock campaign state and the contact
count, verify tenant/environment and lead access, atomically enforce uniqueness,
and persist/enqueue the validating contact in the same transaction. Lead-change
hooks, filters, sweeps, retries and durable job handling are not implemented.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


CONTACT_LIMIT = 100_000


class EnrollDecision(str, Enum):
    ENROLL = "enroll"
    NOT_AUTO_ENROLL = "not_auto_enroll"
    CAMPAIGN_INACTIVE = "campaign_inactive"
    FILTER_NO_MATCH = "filter_no_match"
    ALREADY_PRESENT = "already_present"
    CAP_REACHED = "cap_reached"


@dataclass(frozen=True)
class IntakeSnapshot:
    campaign_type: str
    campaign_status: str
    total_contacts_including_failed: int
    matches_filter: bool
    already_present: bool


def decide_intake(snapshot: IntakeSnapshot) -> EnrollDecision:
    """Decide from a current snapshot; this does not reserve campaign capacity.

    Active intake includes scheduled, running and paused campaigns. Draft and
    launching campaigns are excluded until a durable launch establishes intake.
    Existing contact rows are not duplicated; reenrollment of historical rows
    requires product/schema decisions because the spec also declares a unique
    campaign/phone key. All failed rows count toward the cap.
    """
    if not isinstance(snapshot, IntakeSnapshot):
        raise ValueError("typed snapshot required")
    if snapshot.campaign_type not in {"standard", "auto_enroll"}:
        raise ValueError("unknown campaign type")
    if snapshot.campaign_status not in {"draft", "launching", "scheduled", "running", "paused", "stopped", "completed"}:
        raise ValueError("unknown campaign status")
    if type(snapshot.total_contacts_including_failed) is not int or not 0 <= snapshot.total_contacts_including_failed <= CONTACT_LIMIT:
        raise ValueError("invalid total contact count")
    if type(snapshot.matches_filter) is not bool or type(snapshot.already_present) is not bool:
        raise ValueError("snapshot flags must be booleans")
    if snapshot.campaign_type != "auto_enroll":
        return EnrollDecision.NOT_AUTO_ENROLL
    if snapshot.campaign_status not in {"scheduled", "running", "paused"}:
        return EnrollDecision.CAMPAIGN_INACTIVE
    if not snapshot.matches_filter:
        return EnrollDecision.FILTER_NO_MATCH
    if snapshot.already_present:
        return EnrollDecision.ALREADY_PRESENT
    if snapshot.total_contacts_including_failed >= CONTACT_LIMIT:
        return EnrollDecision.CAP_REACHED
    return EnrollDecision.ENROLL
