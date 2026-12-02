from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
from zoneinfo import ZoneInfo

from app.ai_dialer.calling_window import CallingWindow, Window
from app.ai_dialer.launch_validation import AgentSnapshot, LaunchInput, validate_ready
from app.ai_dialer.outcomes import MetricCondition, OutcomeRule
from app.ai_dialer.sequence_model import Attempt, Destination, Node, Outcome, Sequence


class LaunchGatingTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.node = Node("start", "First", "call", (Attempt(0),), agent_id="agent")
        self.seq = Sequence("start", (self.node,), ())
        self.ready = LaunchInput(self.seq, {"agent": AgentSnapshot("call", False)}, {},
                                 CallingWindow({0: (Window(540, 1080),)}), ZoneInfo("UTC"),
                                 True, True, True, False, False, self.now)

    def check(self, candidate=None, pool=lambda: None):
        return validate_ready(candidate or self.ready, pool_validator=pool)

    def test_ready_pool_consent_billing_identity_san_schedule(self):
        self.assertIsNone(self.check())
        for change, code in (({"consent_confirmed": False}, "consent_missing"),
                             ({"billing_allowed": False}, "billing_blocked"),
                             ({"identity_verified": False}, "identity_unverified"),
                             ({"registry_checks_enabled": True}, "san_unverified"),
                             ({"scheduled_at": self.now + timedelta(minutes=4)}, "schedule_too_soon")):
            self.assertEqual(self.check(replace(self.ready, **change)).code, code)
        self.assertIsNone(self.check(replace(self.ready, scheduled_at=self.now + timedelta(minutes=5))))
        self.assertEqual(self.check(pool=lambda: "Need a default number").code, "number_pool")

    def test_agent_and_graph_precede_later_checks(self):
        node = replace(self.node, agent_id=None)
        candidate = replace(self.ready, sequence=replace(self.seq, nodes=(node,)), consent_confirmed=False)
        self.assertEqual(self.check(candidate).code, "agent_missing")
        self.assertEqual(self.check(replace(self.ready, agents={"agent": AgentSnapshot("sms", False)})).code, "agent_channel")
        self.assertEqual(self.check(replace(self.ready, agents={"agent": AgentSnapshot("call", True)})).code, "transfer_only_agent")
        unreachable = Node("other", "Other", "call", (Attempt(0),), agent_id="agent")
        self.assertEqual(self.check(replace(self.ready, sequence=replace(self.seq, nodes=(self.node, unreachable)))).code, "node_unreachable")

    def test_outcome_condition_and_sms_first(self):
        outcome = Outcome("positive", "Positive", "metrics", Destination("end"))
        node = replace(self.node, outcomes=(outcome,))
        candidate = replace(self.ready, sequence=replace(self.seq, nodes=(node,)))
        self.assertEqual(self.check(candidate).code, "outcome_condition")
        rule = OutcomeRule("positive", "Positive", "metrics", metrics=(MetricCondition("score", ">", 1),))
        self.assertIsNone(self.check(replace(candidate, outcome_rules={"positive": rule})))
        sms = replace(self.node, channel="sms")
        candidate = replace(self.ready, sequence=replace(self.seq, nodes=(sms,)), agents={"agent": AgentSnapshot("sms", False)})
        self.assertEqual(self.check(candidate).code, "sms_agent_speaks_first")


if __name__ == "__main__":
    unittest.main()
