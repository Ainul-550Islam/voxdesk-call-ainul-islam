import unittest
import uuid
from app.telephony.dnc_backfill_plan import LegacyDncRow, plan_dnc_backfill


class InvalidNumber(ValueError):
    pass


def normalize(value):
    if value == "invalid":
        raise InvalidNumber("bad")
    if value == "error":
        raise RuntimeError("unexpected")
    if value == "(202) 555-0123":
        return "+12025550123"
    return value


class DncBackfillPlanTests(unittest.TestCase):
    def setUp(self):
        self.tenant = uuid.uuid4()
        self.other = uuid.uuid4()

    def row(self, phone, tenant=None):
        return LegacyDncRow(uuid.uuid4(), tenant or self.tenant, phone)

    def plan(self, rows, **kwargs):
        return plan_dnc_backfill(rows, normalize=normalize, invalid_exception=InvalidNumber, **kwargs)

    def test_collision_with_existing_canonical_row_not_cross_tenant(self):
        one = self.row("(202) 555-0123")
        two = self.row("+12025550123")
        other = self.row("+12025550123", self.other)
        result = self.plan([one, two, other])
        self.assertFalse(result.batch_has_no_known_blockers)
        self.assertEqual(len(result.collisions), 1)
        self.assertEqual(set(result.collisions[0].row_ids), {one.row_id, two.row_id})
        self.assertEqual(len(result.updates), 1)
        self.assertNotIn("+12025550123", repr(result))
        self.assertNotIn("(202) 555-0123", repr(one))

    def test_invalid_and_sip_are_reviewed_not_silently_dropped(self):
        invalid, endpoint = self.row("invalid"), self.row("sip:user@example.com")
        plan = self.plan([invalid, endpoint])
        self.assertEqual(set(plan.invalid_row_ids), {invalid.row_id, endpoint.row_id})
        self.assertFalse(plan.batch_has_no_known_blockers)

    def test_duplicate_limits_and_unexpected_errors(self):
        row = self.row("+12025550123")
        with self.assertRaises(ValueError):
            self.plan([row, row])
        with self.assertRaises(ValueError):
            self.plan([row, self.row("+12025550124")], max_rows=1)
        with self.assertRaises(RuntimeError):
            self.plan([self.row("error")])
        self.assertTrue(self.plan([row]).batch_has_no_known_blockers)


if __name__ == "__main__":
    unittest.main()
