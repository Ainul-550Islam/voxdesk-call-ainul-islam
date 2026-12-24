import unittest
import uuid
from app.ai_dialer.compliance.internal_dnc_many import InternalDncBatchProvider
from app.ai_dialer.compliance.provider import CheckContext, CheckStatus
from app.telephony.dnc import DncVerdict


class InternalDncManyTests(unittest.IsolatedAsyncioTestCase):
    async def test_scope_dedup_and_exact_statuses(self):
        tenant, env = uuid.uuid4(), uuid.uuid4()
        phones = ["+12025550123", "+12025550124"]
        calls = []
        async def evaluator(session, tid, numbers, **kwargs):
            calls.append((session, tid, numbers, kwargs))
            return {phones[0]: DncVerdict(True, "lead_dnc", phones[0], lead_dnc=True), phones[1]: DncVerdict(False, None, phones[1])}
        provider = InternalDncBatchProvider("session", evaluator, agent_id="agent")
        result = await provider.check_many(phones + [phones[0]], CheckContext(str(tenant), str(env)))
        self.assertEqual((result[phones[0]].status, result[phones[1]].status), (CheckStatus.FAIL, CheckStatus.PASS))
        self.assertEqual(calls, [("session", tenant, phones, {"environment_id": env, "agent_id": "agent"})])

    async def test_incomplete_verdict_and_failure_do_not_become_pass(self):
        phone = "+12025550123"
        async def missing(*args, **kwargs):
            return {}
        ctx = CheckContext(str(uuid.uuid4()), str(uuid.uuid4()))
        provider = InternalDncBatchProvider(None, missing)
        with self.assertRaises(ValueError):
            await provider.check_many([phone], ctx)
        with self.assertRaises(ValueError):
            await provider.check_many(["bad"], ctx)
        async def broken(*args, **kwargs):
            raise RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            await InternalDncBatchProvider(None, broken).check_many([phone], ctx)
        self.assertEqual(await provider.check_many([], ctx), {})


if __name__ == "__main__":
    unittest.main()
