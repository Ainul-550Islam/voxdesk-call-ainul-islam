"""Pure three-way handoff state machine, not a live carrier implementation.

The service integrating this model must durably fence event processing, verify
provider leg identity and permissions, cancel/hang up legs and reconcile
unknown remote outcomes. A transition here never joins or releases audio.
"""
from __future__ import annotations

from enum import Enum
from types import MappingProxyType


class ThreeWayState(str, Enum):
    BRIEFING = "briefing"
    AWAITING_HUMAN = "awaiting_human"
    BRIDGED = "bridged"
    RETURNED_TO_CALLER = "returned_to_caller"
    CALLER_ENDED = "caller_ended"
    ENDED = "ended"


class ThreeWayEvent(str, Enum):
    BRIEFING_COMPLETE = "briefing_complete"
    HUMAN_ACCEPTED = "human_accepted"
    HUMAN_REJECTED = "human_rejected"
    HUMAN_NO_ANSWER = "human_no_answer"
    BRIDGE_ENDED = "bridge_ended"
    CALLER_HUNG_UP = "caller_hung_up"


class InvalidThreeWayTransition(ValueError):
    pass


_TRANSITIONS = MappingProxyType({
    (ThreeWayState.BRIEFING, ThreeWayEvent.BRIEFING_COMPLETE): ThreeWayState.AWAITING_HUMAN,
    (ThreeWayState.BRIEFING, ThreeWayEvent.HUMAN_REJECTED): ThreeWayState.RETURNED_TO_CALLER,
    (ThreeWayState.BRIEFING, ThreeWayEvent.HUMAN_NO_ANSWER): ThreeWayState.RETURNED_TO_CALLER,
    (ThreeWayState.AWAITING_HUMAN, ThreeWayEvent.HUMAN_ACCEPTED): ThreeWayState.BRIDGED,
    (ThreeWayState.AWAITING_HUMAN, ThreeWayEvent.HUMAN_REJECTED): ThreeWayState.RETURNED_TO_CALLER,
    (ThreeWayState.AWAITING_HUMAN, ThreeWayEvent.HUMAN_NO_ANSWER): ThreeWayState.RETURNED_TO_CALLER,
    (ThreeWayState.BRIDGED, ThreeWayEvent.BRIDGE_ENDED): ThreeWayState.ENDED,
    (ThreeWayState.BRIEFING, ThreeWayEvent.CALLER_HUNG_UP): ThreeWayState.CALLER_ENDED,
    (ThreeWayState.AWAITING_HUMAN, ThreeWayEvent.CALLER_HUNG_UP): ThreeWayState.CALLER_ENDED,
    (ThreeWayState.BRIDGED, ThreeWayEvent.CALLER_HUNG_UP): ThreeWayState.CALLER_ENDED,
    (ThreeWayState.RETURNED_TO_CALLER, ThreeWayEvent.CALLER_HUNG_UP): ThreeWayState.CALLER_ENDED,
})


def transition(state: ThreeWayState, event: ThreeWayEvent) -> ThreeWayState:
    """Return next state or reject a late/invalid event; never does I/O."""
    if type(state) is not ThreeWayState or type(event) is not ThreeWayEvent:
        raise InvalidThreeWayTransition("typed state and event required")
    try:
        return _TRANSITIONS[state, event]
    except KeyError as exc:
        raise InvalidThreeWayTransition(f"event {event.value} is invalid in {state.value}") from exc
