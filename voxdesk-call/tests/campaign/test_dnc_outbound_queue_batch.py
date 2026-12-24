import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.db.models import Lead, LeadStatus
from app.telephony import dnc
from app.telephony.outbound import next_callable_leads
from tests.campaign.dnc_lead_screen_fixture import ScreenFixture


class OutboundQueueBatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await ScreenFixture().start()
        self.tenant = SimpleNamespace(id=self.f.tenant, max_call_attempts=3)

    async def asyncTearDown(self):
        await self.f.close()

    async def test_real_queue_batches_and_marks_blocked(self):
        blocked_id = await self.f.add_lead("+12025550126")
        allowed_id = await self.f.add_lead("+12025550144")
        async with self.f.sessions() as session:
            with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(wraps=dnc.evaluate_dnc_many)) as fn, \
                 patch.object(dnc, "is_blocked", new=AsyncMock(side_effect=AssertionError("must batch"))):
                rows = await next_callable_leads(session, self.tenant, self.f.campaign, limit=10)
            self.assertEqual([row.id for row in rows], [allowed_id])
            self.assertIs((await session.get(Lead, blocked_id)).status, LeadStatus.DNC)
            self.assertEqual(fn.await_count, 1)

    async def test_error_does_not_mark_any_lead(self):
        lead_id = await self.f.add_lead("+12025550144")
        async with self.f.sessions() as session:
            with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(side_effect=RuntimeError("database"))):
                with self.assertRaises(RuntimeError):
                    await next_callable_leads(session, self.tenant, self.f.campaign)
            self.assertIs((await session.get(Lead, lead_id)).status, LeadStatus.NEW)
