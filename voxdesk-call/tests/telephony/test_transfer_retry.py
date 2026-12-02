from datetime import datetime, timedelta, timezone
import unittest
from app.telephony.transfer_retry import LegOutcome, RetryAction, RetryPolicy, decide_retry


class TransferRetryTests(unittest.TestCase):
    def setUp(self):
        self.policy = RetryPolicy(3, 10, ("alternate-1", "alternate-2"))
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def decide(self, count, outcome, connected=True):
        return decide_retry(self.policy, primary_target="primary", completed_attempts=count,
                            outcome=outcome, caller_connected=connected, now=self.now)

    def test_alternates_backoff_cap_and_accept(self):
        first = self.decide(1, LegOutcome.NO_ANSWER)
        self.assertEqual((first.action, first.target, first.due_at, first.attempt_number),
                         (RetryAction.RETRY, "alternate-1", self.now + timedelta(seconds=10), 2))
        self.assertEqual(self.decide(2, LegOutcome.REJECTED).target, "alternate-2")
        self.assertEqual(self.decide(3, LegOutcome.FAILED_TERMINAL).action, RetryAction.FALLBACK)
        self.assertEqual(self.decide(2, LegOutcome.ACCEPTED).action, RetryAction.COMPLETE)

    def test_unknown_and_hangup_never_retry(self):
        self.assertEqual(self.decide(1, LegOutcome.UNKNOWN).action, RetryAction.WAIT_RECONCILIATION)
        self.assertEqual(self.decide(3, LegOutcome.UNKNOWN).action, RetryAction.WAIT_RECONCILIATION)
        self.assertEqual(self.decide(1, LegOutcome.UNKNOWN, False).action, RetryAction.STOP_CALLER_ENDED)

    def test_invalid_inputs(self):
        with self.assertRaises(ValueError):
            RetryPolicy(True, 1)
        with self.assertRaises(ValueError):
            self.decide(0, LegOutcome.NO_ANSWER)
        with self.assertRaises(ValueError):
            self.decide(1, "no_answer")


if __name__ == "__main__":
    unittest.main()
