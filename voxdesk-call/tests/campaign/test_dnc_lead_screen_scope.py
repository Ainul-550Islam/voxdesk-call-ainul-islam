import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.telephony.dnc_lead_screen import LeadScreenError, screen_leads


class LeadScreenScopeTests(unittest.IsolatedAsyncioTestCase):
    async def test_cross_tenant_environment_and_duplicate_ids_fail_before_evaluator(self):
        tenant, env, other, lead_id = (uuid.uuid4() for _ in range(4))
        good = SimpleNamespace(id=lead_id, tenant_id=tenant, environment_id=env, phone="+12025550123")
        with patch("app.telephony.dnc.evaluate_dnc_many", new=AsyncMock()) as fn:
            for leads in ([good, good], [SimpleNamespace(id=uuid.uuid4(), tenant_id=other, environment_id=env, phone="x")],
                          [SimpleNamespace(id=uuid.uuid4(), tenant_id=tenant, environment_id=other, phone="x")]):
                with self.assertRaises(LeadScreenError):
                    await screen_leads(None, tenant_id=tenant, environment_id=env, leads=leads)
            self.assertEqual(fn.await_count, 0)

    async def test_bad_scope_or_page_size_fails(self):
        t, e = uuid.uuid4(), uuid.uuid4()
        for size in (0, -1, 10001, True, 1.0):
            with self.assertRaises(LeadScreenError):
                await screen_leads(None, tenant_id=t, environment_id=e, leads=[], page_size=size)
        with self.assertRaises(LeadScreenError):
            await screen_leads(None, tenant_id=t, environment_id=None, leads=[])

    async def test_empty_never_queries(self):
        with patch("app.telephony.dnc.evaluate_dnc_many", new=AsyncMock()) as fn:
            self.assertEqual(await screen_leads(None, tenant_id=uuid.uuid4(), environment_id=uuid.uuid4(), leads=[]), {})
            fn.assert_not_awaited()
