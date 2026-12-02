"""Negative control: pre-screening can become stale; the existing gate rechecks."""
import unittest
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import insert, select
from app.contact_center_v2.errors import ContactCenterV2Error
from app.contact_center_v2.policy import assert_contact_callable, prepare_contacts
from app.db.contact_center_v2_models import DialerContact
from app.db.enterprise_models import DncEntry
from app.db.models import Lead
from app.leads.models import LeadConsent
from app.telephony import dnc
from tests.campaign.dnc_lead_screen_fixture import ScreenFixture


class ScrubStalenessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await ScreenFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_new_opt_out_after_preparation_is_seen_by_contact_gate(self):
        lead_id = await self.f.add_lead("+12025550144")
        async with self.f.engine.begin() as conn:
            await conn.execute(insert(LeadConsent.__table__), dict(
                id=uuid.uuid4(), tenant_id=self.f.tenant, environment_id=self.f.env,
                lead_id=lead_id, channel="voice", decision="granted", source="signed",
                recorded_at=datetime.now(timezone.utc), version=1,
            ))
        async with self.f.sessions() as session:
            self.assertEqual((await prepare_contacts(session, self.f.policy))["eligible"], 1)
            contact = await session.scalar(select(DialerContact).where(DialerContact.lead_id == lead_id))
            lead = await session.get(Lead, lead_id)
            await session.execute(insert(DncEntry.__table__), dict(
                id=uuid.uuid4(), tenant_id=self.f.tenant, phone=lead.phone, reason="opt_out", source="test",
            ))
            with patch.object(dnc, "is_blocked", new=AsyncMock(wraps=dnc.is_blocked)) as single:
                with self.assertRaises(ContactCenterV2Error) as exc:
                    await assert_contact_callable(session, self.f.policy, contact, lead)
            self.assertEqual(exc.exception.code, "contact_blocked")
            self.assertEqual(single.await_count, 1)
            self.assertEqual(contact.state, "blocked")
