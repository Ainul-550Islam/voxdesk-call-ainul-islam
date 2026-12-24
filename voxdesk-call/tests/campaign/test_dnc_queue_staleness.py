"""Verify the existing dial_lead gate is not removed by queue batching."""
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import insert
from app.db.enterprise_models import DncEntry
from app.telephony import dnc
from app.telephony.outbound import dial_lead, next_callable_leads
from tests.campaign.dnc_lead_screen_fixture import ScreenFixture


class QueueStalenessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await ScreenFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_opt_out_after_queue_selection_blocks_before_provider(self):
        lead_id = await self.f.add_lead("+12025550144")
        async with self.f.sessions() as session:
            queue = await next_callable_leads(session, SimpleNamespace(id=self.f.tenant, max_call_attempts=3), self.f.campaign)
            self.assertEqual([lead.id for lead in queue], [lead_id])
            await session.execute(insert(DncEntry.__table__), dict(
                id=uuid.uuid4(), tenant_id=self.f.tenant, phone=queue[0].phone, reason="opt_out", source="test",
            ))
            with patch("app.telephony.outbound._find_recipient_for_lead", new=AsyncMock(return_value=None)), \
                 patch("app.telephony.outbound._twilio_client") as provider, \
                 patch.object(dnc, "is_blocked", new=AsyncMock(wraps=dnc.is_blocked)) as single:
                result = await dial_lead(session, queue[0], campaign=self.f.campaign, batch=SimpleNamespace(agent_id=""))
            self.assertIsNone(result)
            self.assertEqual(single.await_count, 1)
            provider.assert_not_called()
