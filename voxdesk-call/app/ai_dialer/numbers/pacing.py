"""Pure pacing arithmetic; production admission requires atomic shared gates."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PacingResult:
    within_limits: bool
    reason: str | None
    effective_campaign_limit: int
    consumes_attempt_while_waiting: bool = False


def effective_limits(*, workspace_limit: int, reserved_inbound: int, campaign_limit: int | None) -> int:
    """Return the smaller campaign and outbound workspace capacity."""
    for name, value in (("workspace_limit", workspace_limit), ("reserved_inbound", reserved_inbound)):
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if reserved_inbound > workspace_limit:
        raise ValueError("reserved_inbound exceeds workspace_limit")
    if campaign_limit is None:
        campaign_limit = workspace_limit // 2
    if type(campaign_limit) is not int or campaign_limit < 0:
        raise ValueError("campaign_limit must be a non-negative integer or None")
    return min(campaign_limit, workspace_limit - reserved_inbound)


def evaluate_pacing(
    *,
    channel: str,
    workspace_limit: int,
    reserved_inbound: int,
    campaign_limit: int | None,
    campaign_active_calls: int,
    workspace_active_outbound_calls: int,
    workspace_active_total_calls: int,
    cps_available: bool,
) -> PacingResult:
    """Compare a snapshot; never reserve a slot, consume CPS or start a call.

    The caller must recheck and acquire shared capacity atomically, using the
    actual provider CPS gate and allow_burst=False. A favorable snapshot is
    not an admission authorization. SMS bypasses these call-specific limits,
    not consent, campaign status, billing or other safety gates.
    """
    cap = effective_limits(workspace_limit=workspace_limit, reserved_inbound=reserved_inbound,
                           campaign_limit=campaign_limit)
    for name, value in (("campaign_active_calls", campaign_active_calls),
                        ("workspace_active_outbound_calls", workspace_active_outbound_calls),
                        ("workspace_active_total_calls", workspace_active_total_calls)):
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if campaign_active_calls > workspace_active_outbound_calls or workspace_active_outbound_calls > workspace_active_total_calls:
        raise ValueError("active call counts are inconsistent")
    if type(cps_available) is not bool:
        raise ValueError("cps_available must be a boolean")
    if channel == "sms":
        return PacingResult(True, None, cap)
    if channel != "call":
        raise ValueError("channel must be call or sms")
    if campaign_active_calls >= cap:
        return PacingResult(False, "campaign_capacity", cap)
    if workspace_active_outbound_calls >= workspace_limit - reserved_inbound:
        return PacingResult(False, "workspace_outbound_capacity", cap)
    if workspace_active_total_calls >= workspace_limit:
        return PacingResult(False, "workspace_total_capacity", cap)
    if not cps_available:
        return PacingResult(False, "provider_cps", cap)
    return PacingResult(True, None, cap)
