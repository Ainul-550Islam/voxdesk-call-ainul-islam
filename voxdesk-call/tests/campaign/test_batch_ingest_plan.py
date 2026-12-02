import unittest
from app.telephony.batch_ingest_plan import DuplicateRecipient, plan_recipients


class IngestPlanTests(unittest.TestCase):
    def plan(self, phones, *, existing=frozenset(), skip=True):
        return plan_recipients(phones, existing_phones=existing, skip_duplicates=skip,
                               phone_of=lambda x: x, normalize=lambda x: x.strip())

    def test_stable_dedup_and_no_mutation(self):
        existing = frozenset({"one"})
        plan = self.plan(["one", "two", "two", "three"], existing=existing)
        self.assertEqual(plan.accepted, (("two", "two"), ("three", "three")))
        self.assertEqual((plan.skipped, len(plan.all_phones)), (2, 3))
        self.assertEqual(existing, frozenset({"one"}))
        self.assertNotIn("two", repr(plan))

    def test_duplicate_rejected_before_caller_gets_plan(self):
        with self.assertRaises(DuplicateRecipient) as exc:
            self.plan(["new", "old"], existing=frozenset({"old"}), skip=False)
        self.assertEqual(exc.exception.phone, "old")
        self.assertNotIn("old", str(exc.exception))


if __name__ == "__main__":
    unittest.main()
