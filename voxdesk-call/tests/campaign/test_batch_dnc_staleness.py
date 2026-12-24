"""Negative control: ingestion DNC snapshots cannot authorize later dialing."""
import unittest
from unittest.mock import patch
from app.api import batch_call_routes as routes
from app.db.enterprise_models import DncEntry
from app.telephony import dnc
from tests.campaign.batch_ingest_fixture import RouteFixture


class BatchDncStalenessTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await RouteFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_opt_out_after_prefetch_requires_later_gate(self):
        phone = "+12025550124"
        original = dnc.evaluate_dnc_many
        async def opt_out_after_snapshot(session, tenant_id, phones, **kwargs):
            result = await original(session, tenant_id, phones, **kwargs)
            session.add(DncEntry(tenant_id=tenant_id, phone=phone, reason="late_opt_out", source="test"))
            await session.flush()
            return result
        with patch.object(dnc, "evaluate_dnc_many", new=opt_out_after_snapshot):
            async with self.f.sessions() as session:
                request = routes.BatchAddRecipients(recipients=[routes.RecipientInput(phone=phone)])
                result = await routes.add_recipients(self.f.batch_id, request, ctx=self.f.ctx, session=session)
                self.assertEqual(result["dnc_blocked"], 0)  # stale ingestion snapshot
                blocked, reason = await dnc.is_blocked(session, self.f.tenant, phone, environment_id=self.f.env, agent_id="agent")
                self.assertTrue(blocked)
                self.assertEqual(reason, "dnc_entry:late_opt_out")


if __name__ == "__main__":
    unittest.main()
