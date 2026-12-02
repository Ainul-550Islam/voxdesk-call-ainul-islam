"""Offline tests of sequence graph validation and starter templates."""
from __future__ import annotations

from dataclasses import replace
import unittest

from app.ai_dialer.sequence_model import (
    Attempt,
    Destination,
    Node,
    Outcome,
    Sequence,
    call_and_sms_followup,
    default_sequence,
    multi_stage_followup,
    validate_graph,
)


def node(key: str, destination: Destination | None = None) -> Node:
    return Node(key, key, "call", (Attempt(0),), no_response=destination or Destination("end"))


def codes(sequence: Sequence) -> set[str]:
    return {issue.code for issue in validate_graph(sequence)}


class SequenceModelTests(unittest.TestCase):
    def test_default_attempt_offsets_and_defaults(self) -> None:
        sequence = default_sequence()
        self.assertEqual(validate_graph(sequence), ())
        elapsed = 0
        days = []
        for attempt in sequence.nodes[0].attempts:
            elapsed += attempt.delay_s
            days.append(elapsed // 86400)
        self.assertEqual(days, [0, 3, 10, 20])
        self.assertEqual(sequence.calling_window_days, tuple(range(7)))
        self.assertEqual((sequence.calling_window_start, sequence.calling_window_end), ("09:00", "18:00"))
        self.assertEqual(sequence.fallback_timezone, "America/Los_Angeles")
        self.assertTrue(sequence.double_dial)
        self.assertTrue(sequence.auto_callbacks)
        self.assertTrue(next(x for x in sequence.global_outcomes if x.key == "do_not_call").immutable)
        self.assertIsNone(sequence.nodes[0].agent_id)

    def test_starter_templates_are_structurally_valid(self) -> None:
        for factory in (call_and_sms_followup, multi_stage_followup):
            with self.subTest(factory=factory.__name__):
                sequence = factory()
                self.assertEqual(validate_graph(sequence), ())
                self.assertEqual(len(sequence.nodes), 2)
                self.assertTrue(all(item.agent_id is None for item in sequence.nodes))
        self.assertEqual(call_and_sms_followup().nodes[1].channel, "sms")
        self.assertEqual(multi_stage_followup().nodes[1].channel, "call")

    def test_rejects_missing_duplicate_and_unknown_nodes(self) -> None:
        self.assertTrue({"nodes_missing", "start_invalid"} <= codes(Sequence("a", (), ())))
        sequence = Sequence("a", (node("a"), node("a"), node("b")), ())
        self.assertTrue({"node_key_duplicate", "node_unreachable"} <= codes(sequence))
        sequence = Sequence("a", (node("a", Destination("node", "missing")),), ())
        self.assertIn("destination_unknown", codes(sequence))

    def test_rejects_self_loop_and_disconnected_cycle(self) -> None:
        self.assertIn("cycle", codes(Sequence("a", (node("a", Destination("node", "a")),), ())))
        sequence = Sequence("a", (
            node("a"), node("b", Destination("node", "c")), node("c", Destination("node", "b")),
        ), ())
        self.assertTrue({"cycle", "node_unreachable"} <= codes(sequence))

    def test_node_outcomes_and_global_outcomes_add_edges(self) -> None:
        branch = Outcome("branch", "Branch", "metrics", Destination("node", "b"))
        sequence = Sequence("a", (replace(node("a"), outcomes=(branch,)), node("b")), ())
        self.assertEqual(validate_graph(sequence), ())
        global_branch = replace(branch, key="global")
        sequence = replace(sequence, global_outcomes=(global_branch,))
        self.assertIn("cycle", codes(sequence))

    def test_invalid_attempt_and_no_response(self) -> None:
        bad = Node("a", "a", "call", (Attempt(10), Attempt(-1)),
                   no_response=Destination("end_success"))
        found = codes(Sequence("a", (bad,), ()))
        self.assertTrue({"first_attempt_delayed", "delay_invalid", "no_response_success"} <= found)
        self.assertIn("attempts_missing", codes(Sequence("a", (replace(bad, attempts=()),), ())))

    def test_unknown_destination_kind_and_inconsistent_node_key(self) -> None:
        bad = node("a", Destination("end", "b"))
        self.assertIn("destination_invalid", codes(Sequence("a", (bad,), ())))
        bad = node("a", Destination("node"))
        self.assertIn("destination_missing", codes(Sequence("a", (bad,), ())))
        bad = node("a", Destination("unknown"))
        self.assertIn("destination_invalid", codes(Sequence("a", (bad,), ())))

    def test_large_acyclic_graph_does_not_use_recursion(self) -> None:
        size = 2000
        nodes = tuple(node(str(i), Destination("node", str(i + 1))) if i < size - 1
                      else node(str(i)) for i in range(size))
        self.assertEqual(validate_graph(Sequence("0", nodes, ())), ())


if __name__ == "__main__":
    unittest.main()
