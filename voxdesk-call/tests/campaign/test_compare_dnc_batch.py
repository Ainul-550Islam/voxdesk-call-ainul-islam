import unittest
import uuid
from app.telephony.dnc import DncVerdict
from scripts.compare_dnc_batch import compare


class CompareBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_comparison_detects_mismatch_without_pii(self):
        a, b, c = "+12025550123", "+12025550124", "+12025550125"
        async def single(session, tenant, phone, **kwargs):
            return DncVerdict(phone == a, "lead_dnc" if phone == a else None, phone, lead_dnc=phone == a)
        async def batch(session, tenant, phones, **kwargs):
            return {a: DncVerdict(False, None, a), b: DncVerdict(True, "lead_dnc", b, lead_dnc=True), c: DncVerdict(False, None, c, policy_blocked=True)}
        result = await compare(None, uuid.uuid4(), [a, b, c, a], environment_id=uuid.uuid4(), single=single, batch=batch)
        self.assertEqual((result.compared, result.false_negatives, result.false_positives, result.other_mismatches), (3, 1, 1, 1))
        self.assertFalse(result.cutover_authorized)
        self.assertNotIn(a, repr(result))

    async def test_wrong_keys_fail(self):
        async def batch(*args, **kwargs):
            return {}
        with self.assertRaises(ValueError):
            await compare(None, uuid.uuid4(), ["+12025550123"], environment_id=None, batch=batch)


if __name__ == "__main__":
    unittest.main()
