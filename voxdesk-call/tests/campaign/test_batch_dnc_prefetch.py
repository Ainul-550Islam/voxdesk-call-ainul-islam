import unittest
import uuid
from app.telephony.batch_dnc_prefetch import prefetch_dnc
from app.telephony.dnc import DncVerdict


class PrefetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_batch_scope_and_no_call_when_disabled(self):
        tenant, env, phone = uuid.uuid4(), uuid.uuid4(), "+12025550123"
        calls = []
        async def evaluator(session, tid, phones, **kwargs):
            calls.append((tid, phones, kwargs))
            return {phone: DncVerdict(True, "lead_dnc", phone, lead_dnc=True)}
        result = await prefetch_dnc(None, tenant_id=tenant, environment_id=env, agent_id="agent", phones=[phone], enabled=True, evaluator=evaluator)
        self.assertTrue(result[phone].blocked)
        self.assertEqual(calls, [(tenant, [phone], {"environment_id": env, "agent_id": "agent"})])
        self.assertEqual(await prefetch_dnc(None, tenant_id=tenant, environment_id=env, agent_id=None, phones=[phone], enabled=False, evaluator=evaluator), {})
        self.assertEqual(len(calls), 1)

    async def test_partial_or_inconsistent_results_fail_closed(self):
        tenant, phone = uuid.uuid4(), "+12025550123"
        for verdicts in ({}, {phone: DncVerdict(False, None, "other")}, {phone: DncVerdict(False, "bad", phone)}, {phone: object()}):
            async def evaluator(*args, value=verdicts, **kwargs):
                return value
            with self.subTest(verdicts=repr(verdicts)), self.assertRaises(ValueError):
                await prefetch_dnc(None, tenant_id=tenant, environment_id=None, agent_id=None, phones=[phone], enabled=True, evaluator=evaluator)


if __name__ == "__main__":
    unittest.main()
