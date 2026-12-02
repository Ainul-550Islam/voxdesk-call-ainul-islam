import unittest
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import insert, select
from app.contact_center_v2.policy import prepare_contacts
from app.db.contact_center_v2_models import DialerContact
from app.leads.models import LeadConsent
from app.telephony import dnc
from tests.campaign.dnc_lead_screen_fixture import ScreenFixture


class PrepareContactsBatchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await ScreenFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_real_preparation_uses_one_dnc_batch_for_small_page(self):
        blocked = await self.f.add_lead("+12025550126")
        allowed = await self.f.add_lead("+12025550144")
        async with self.f.engine.begin() as conn:
            await conn.execute(insert(LeadConsent.__table__), [dict(
                id=uuid.uuid4(), tenant_id=self.f.tenant, environment_id=self.f.env,
                lead_id=lead_id, channel="voice", decision="granted", source="signed",
                recorded_at=datetime.now(timezone.utc), version=1,
            ) for lead_id in (blocked, allowed)])
        async with self.f.sessions() as session:
            with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(wraps=dnc.evaluate_dnc_many)) as fn, \
                 patch.object(dnc, "is_blocked", new=AsyncMock(side_effect=AssertionError("must batch"))):
                result = await prepare_contacts(session, self.f.policy)
            self.assertEqual(result, {"leads": 2, "eligible": 1, "blocked": 1})
            self.assertEqual(fn.await_count, 1)
            rows = (await session.execute(select(DialerContact))).scalars().all()
            contacts = {c.lead_id: c for c in rows}
            self.assertEqual(contacts[blocked].state, "blocked")
            self.assertEqual(contacts[allowed].state, "eligible")
            self.assertEqual(contacts[blocked].block_reason, "dnc_entry:legacy")
            self.assertTrue(contacts[allowed].scrub_fingerprint)

    async def test_failure_propagates_before_contact_or_policy_scrub_updates(self):
        await self.f.add_lead("+12025550144")
        async with self.f.sessions() as session:
            with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(side_effect=RuntimeError("database"))):
                with self.assertRaises(RuntimeError):
                    await prepare_contacts(session, self.f.policy)
            self.assertEqual((await session.execute(select(DialerContact))).scalars().all(), [])
            self.assertIsNone(self.f.policy.dnc_scrubbed_at)
            self.assertEqual(self.f.policy.dnc_scrub_version, "")
