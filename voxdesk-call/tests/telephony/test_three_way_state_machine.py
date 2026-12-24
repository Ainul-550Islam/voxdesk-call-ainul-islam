import unittest
from app.telephony.three_way import InvalidThreeWayTransition, ThreeWayEvent as E, ThreeWayState as S, transition


class ThreeWayStateMachineTests(unittest.TestCase):
    def test_accept_and_reject(self):
        self.assertEqual(transition(transition(S.BRIEFING, E.BRIEFING_COMPLETE), E.HUMAN_ACCEPTED), S.BRIDGED)
        self.assertEqual(transition(S.AWAITING_HUMAN, E.HUMAN_REJECTED), S.RETURNED_TO_CALLER)
        self.assertEqual(transition(S.BRIEFING, E.HUMAN_NO_ANSWER), S.RETURNED_TO_CALLER)

    def test_caller_hangup_cannot_later_bridge(self):
        state = transition(S.BRIEFING, E.CALLER_HUNG_UP)
        with self.assertRaises(InvalidThreeWayTransition):
            transition(state, E.HUMAN_ACCEPTED)
        self.assertEqual(transition(S.BRIDGED, E.CALLER_HUNG_UP), S.CALLER_ENDED)

    def test_invalid_states_and_late_events(self):
        for state in (S.CALLER_ENDED, S.ENDED):
            for event in E:
                with self.assertRaises(InvalidThreeWayTransition):
                    transition(state, event)
        with self.assertRaises(InvalidThreeWayTransition):
            transition("briefing", E.BRIEFING_COMPLETE)
        with self.assertRaises(InvalidThreeWayTransition):
            transition(S.BRIEFING, E.HUMAN_ACCEPTED)


if __name__ == "__main__":
    unittest.main()
