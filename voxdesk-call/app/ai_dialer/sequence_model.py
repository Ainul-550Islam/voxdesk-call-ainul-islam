"""In-memory sequence graphs and starter templates, with no I/O.

The graph validator checks graph structure only. Agent/channel compatibility,
consent, calling-window legality, billing, DNC and provider safety are the
responsibility of launch validation and runtime services, which are not part
of this module. Templates have no assigned agents and cannot by themselves
make a campaign ready to launch.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Literal


Channel = Literal["call", "sms"]
DestinationKind = Literal["node", "end", "end_success"]
ConditionKind = Literal["metrics", "prompt", "builtin"]


@dataclass(frozen=True)
class Attempt:
    """Delay from the previous attempt's start, with attempt one immediate."""

    delay_s: int
    leave_voicemail: bool = False
    voicemail_mode: str = "agent_default"


@dataclass(frozen=True)
class Destination:
    kind: DestinationKind
    node_key: str | None = None


@dataclass(frozen=True)
class Outcome:
    key: str
    name: str
    condition_kind: ConditionKind
    destination: Destination
    immutable: bool = False
    delay_s: int = 0


@dataclass(frozen=True)
class Node:
    key: str
    name: str
    channel: Channel
    attempts: tuple[Attempt, ...]
    outcomes: tuple[Outcome, ...] = ()
    no_response: Destination = Destination("end")
    agent_id: str | None = None


@dataclass(frozen=True)
class Sequence:
    start: str
    nodes: tuple[Node, ...]
    global_outcomes: tuple[Outcome, ...]
    calling_window_start: str = "09:00"
    calling_window_end: str = "18:00"
    calling_window_days: tuple[int, ...] = (0, 1, 2, 3, 4, 5, 6)
    timezone_mode: str = "contact_local"
    fallback_timezone: str = "America/Los_Angeles"
    double_dial: bool = True
    auto_callbacks: bool = True


@dataclass(frozen=True)
class GraphIssue:
    code: str
    message: str
    node_key: str | None = None


def _destination_issue(destination: Destination, keys: set[str], owner: str) -> GraphIssue | None:
    if destination.kind == "node":
        if not isinstance(destination.node_key, str) or not destination.node_key.strip():
            return GraphIssue("destination_missing", f"{owner} needs a destination node")
        if destination.node_key not in keys:
            return GraphIssue("destination_unknown", f"{owner} references an unknown node")
    elif destination.kind in ("end", "end_success"):
        if destination.node_key is not None:
            return GraphIssue("destination_invalid", f"{owner} has an unexpected node key")
    else:
        return GraphIssue("destination_invalid", f"{owner} has an unknown destination type")
    return None


def validate_graph(sequence: Sequence) -> tuple[GraphIssue, ...]:
    """Check node keys, destinations, reachability and cycles deterministically.

    Global outcome node destinations are considered reachable from every node:
    they can be selected at any step. This conservative interpretation rejects
    a global node destination that forms a self-loop. Global end outcomes add
    no graph edge. A ``no_response`` outcome cannot end successfully.
    """
    issues: list[GraphIssue] = []
    keys: set[str] = set()
    for node in sequence.nodes:
        if not isinstance(node.key, str) or not node.key.strip():
            issues.append(GraphIssue("node_key_missing", "Node key must not be empty"))
        elif node.key in keys:
            issues.append(GraphIssue("node_key_duplicate", f"Duplicate node key: {node.key}", node.key))
        else:
            keys.add(node.key)
    if not sequence.nodes:
        issues.append(GraphIssue("nodes_missing", "Sequence needs at least one node"))
    if sequence.start not in keys:
        issues.append(GraphIssue("start_invalid", "Start must reference a sequence node"))

    edges: dict[str, set[str]] = {key: set() for key in keys}
    for node in sequence.nodes:
        if node.key not in edges:
            continue
        if node.channel not in ("call", "sms"):
            issues.append(GraphIssue("channel_invalid", "Node channel must be call or sms", node.key))
        if not node.attempts:
            issues.append(GraphIssue("attempts_missing", "Node needs at least one attempt", node.key))
        for index, attempt in enumerate(node.attempts):
            if type(attempt.delay_s) is not int or attempt.delay_s < 0:
                issues.append(GraphIssue("delay_invalid", "Attempt delay must be a non-negative integer", node.key))
            elif index == 0 and attempt.delay_s != 0:
                issues.append(GraphIssue("first_attempt_delayed", "First attempt must be immediate", node.key))
        destinations = [("No Response", node.no_response)]
        for outcome in node.outcomes:
            if type(outcome.delay_s) is not int or outcome.delay_s < 0:
                issues.append(GraphIssue("outcome_delay_invalid", "Outcome delay must be a non-negative integer", node.key))
            destinations.append((f"Outcome {outcome.key}", outcome.destination))
        for outcome in sequence.global_outcomes:
            destinations.append((f"Global outcome {outcome.key}", outcome.destination))
        if node.no_response.kind == "end_success":
            issues.append(GraphIssue("no_response_success", "No Response cannot end as successful", node.key))
        for owner, destination in destinations:
            issue = _destination_issue(destination, keys, owner)
            if issue is not None:
                issues.append(GraphIssue(issue.code, issue.message, node.key))
            elif destination.kind == "node":
                assert destination.node_key is not None
                edges[node.key].add(destination.node_key)

    if sequence.start in edges:
        seen = {sequence.start}
        queue = deque([sequence.start])
        while queue:
            key = queue.popleft()
            for target in sorted(edges[key]):
                if target not in seen:
                    seen.add(target)
                    queue.append(target)
        for key in sorted(keys - seen):
            issues.append(GraphIssue("node_unreachable", f"Node {key} is not reachable from Start", key))

    indegree = {key: 0 for key in keys}
    for targets in edges.values():
        for target in targets:
            indegree[target] += 1
    pending = deque(sorted(key for key, degree in indegree.items() if degree == 0))
    visited = 0
    while pending:
        key = pending.popleft()
        visited += 1
        for target in sorted(edges[key]):
            indegree[target] -= 1
            if indegree[target] == 0:
                pending.append(target)
    if visited != len(keys):
        issues.append(GraphIssue("cycle", "Sequence contains a cycle"))
    return tuple(issues)


def _global_outcomes() -> tuple[Outcome, ...]:
    return (
        Outcome("success", "Success", "builtin", Destination("end_success")),
        Outcome("not_interested", "Not Interested", "builtin", Destination("end")),
        Outcome("do_not_call", "Do Not Call", "builtin", Destination("end"), immutable=True),
    )


def default_sequence() -> Sequence:
    """Return the specified day 0, 3, 10 and 20 default call sequence."""
    day = 24 * 60 * 60
    call = Node("call_1", "Conversation 1", "call", tuple(
        Attempt(delay) for delay in (0, 3 * day, 7 * day, 10 * day)
    ))
    return Sequence(start=call.key, nodes=(call,), global_outcomes=_global_outcomes())


def call_and_sms_followup() -> Sequence:
    """Return an unassigned call node followed by SMS after No Response."""
    base = default_sequence()
    original = base.nodes[0]
    call = Node(original.key, original.name, original.channel, original.attempts,
                no_response=Destination("node", "sms_1"))
    sms = Node("sms_1", "SMS follow-up", "sms", (Attempt(0),))
    return Sequence(start=call.key, nodes=(call, sms), global_outcomes=base.global_outcomes)


def multi_stage_followup() -> Sequence:
    """Return two unassigned call nodes linked by No Response."""
    base = default_sequence()
    original = base.nodes[0]
    call = Node(original.key, original.name, original.channel, original.attempts,
                no_response=Destination("node", "call_2"))
    followup = Node("call_2", "Conversation 2", "call", (Attempt(0),))
    return Sequence(start=call.key, nodes=(call, followup), global_outcomes=base.global_outcomes)
