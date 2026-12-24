import unittest
from pydantic import ValidationError
from app.ai_dialer.schemas import AttemptIn, CallingWindowIn, DestinationIn, MetricIn, NumberIn, NumbersIn, OutcomeIn, SequenceNodeIn, WindowIn


class SequenceSchemaTests(unittest.TestCase):
    def test_node_attempt_conditions_and_destinations(self):
        condition = MetricIn(variable="score", op=">", value=3)
        outcome = OutcomeIn(id="o1", name="Success", condition_type="metrics", metrics=[condition], destination=DestinationIn(type="end_success"))
        node = SequenceNodeIn(key="one", name="First", channel="call", agent_id="agent", attempts=[AttemptIn()], outcomes=[outcome])
        self.assertEqual(node.no_response.type, "end")
        many = SequenceNodeIn(key="many", name="Many", channel="call", agent_id="agent", attempts=[AttemptIn()] * 1001)
        self.assertEqual(len(many.attempts), 1001)
        with self.assertRaises(ValidationError):
            SequenceNodeIn(key="x", name="X", channel="call", agent_id="a", attempts=[AttemptIn(delay_s=1)])
        with self.assertRaises(ValidationError):
            DestinationIn(type="node")
        with self.assertRaises(ValidationError):
            OutcomeIn(id="x", name="X", condition_type="metrics", destination=DestinationIn(type="end"))
        with self.assertRaises(ValidationError):
            SequenceNodeIn(key="x", name="X", channel="call", agent_id="a", attempts=[AttemptIn()], no_response=DestinationIn(type="end_success"))

    def test_window_and_pool(self):
        a = WindowIn(weekday=0, start_minute=540, end_minute=720)
        b = WindowIn(weekday=0, start_minute=780, end_minute=1080)
        self.assertEqual(len(CallingWindowIn(windows=[a, b]).windows), 2)
        self.assertEqual(NumbersIn(numbers=[NumberIn(number_id="n1", is_default=True)]).mode, "local_presence")
        with self.assertRaises(ValidationError):
            CallingWindowIn(windows=[a, WindowIn(weekday=0, start_minute=600, end_minute=780)])
        with self.assertRaises(ValidationError):
            WindowIn(weekday=0, start_minute=539, end_minute=720)
        with self.assertRaises(ValidationError):
            NumbersIn(numbers=[NumberIn(number_id="n1", is_default=True), NumberIn(number_id="n1")])


if __name__ == "__main__":
    unittest.main()
