"""Fake-only tests for the single-number internal DNC adapter."""
from __future__ import annotations

from types import SimpleNamespace
import unittest
import uuid

from app.ai_dialer.compliance.internal_dnc import InternalDncProvider
from app.ai_dialer.compliance.provider import CheckContext, CheckStatus


class InternalDncTests(unittest.IsolatedAsyncioTestCase):
    async def test_forwards_tenant_environment_and_agent(self) -> None:
        tenant, environment = uuid.uuid4(), uuid.uuid4()
        calls = []
        async def evaluator(session, tenant_id, phone, *, environment_id, agent_id):
            calls.append((session, tenant_id, phone, environment_id, agent_id))
            return SimpleNamespace(blocked=True)
        provider = InternalDncProvider("session", evaluator, agent_id="agent")
        result = await provider.check("+12025550123", CheckContext(str(tenant), str(environment)))
        self.assertEqual(result.status, CheckStatus.FAIL)
        self.assertEqual(result.reason, "Marked Do Not Call in VoxDesk")
        self.assertEqual(calls, [("session", tenant, "+12025550123", environment, "agent")])

    async def test_invalid_result_does_not_pass(self) -> None:
        async def evaluator(*args, **kwargs):
            return SimpleNamespace(blocked="false")
        provider = InternalDncProvider(object(), evaluator)
        ctx = CheckContext(str(uuid.uuid4()), str(uuid.uuid4()))
        self.assertEqual((await provider.check("+12025550123", ctx)).status, CheckStatus.ERROR)
        with self.assertRaises(ValueError):
            await provider.check("raw-number", ctx)
        with self.assertRaises(ValueError):
            await provider.check("+12025550123", CheckContext("bad-id", "bad-id"))

    async def test_pass_and_evaluator_error_propagation(self) -> None:
        async def allowed(*args, **kwargs):
            return SimpleNamespace(blocked=False)
        ctx = CheckContext(str(uuid.uuid4()), str(uuid.uuid4()))
        self.assertEqual((await InternalDncProvider(None, allowed).check("+12025550123", ctx)).status, CheckStatus.PASS)
        async def broken(*args, **kwargs):
            raise RuntimeError("unavailable")
        with self.assertRaises(RuntimeError):
            await InternalDncProvider(None, broken).check("+12025550123", ctx)


if __name__ == "__main__":
    unittest.main()
