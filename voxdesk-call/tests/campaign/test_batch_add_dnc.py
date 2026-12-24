import unittest
from unittest.mock import AsyncMock, patch
from sqlalchemy import select
from app.api import batch_call_routes as routes
from app.db.enterprise_models import BatchRecipient, BatchRecipientStatus
from app.db.models import Lead
from app.telephony import dnc
from tests.campaign.batch_ingest_fixture import RouteFixture


class BatchAddDncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await RouteFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_one_batch_screen_and_real_recipient_rows(self):
        original = dnc.evaluate_dnc_many
        with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(wraps=original)) as batch_eval, \
             patch.object(dnc, "is_blocked", new=AsyncMock(side_effect=AssertionError("unexpected per-recipient screen"))):
            async with self.f.sessions() as session:
                result = await routes.add_recipients(self.f.batch_id, routes.BatchAddRecipients(recipients=[
                    routes.RecipientInput(phone="+12025550123", name="blocked"),
                    routes.RecipientInput(phone="+12025550124", name="ok")]), ctx=self.f.ctx, session=session)
                self.assertEqual((result["added"], result["dnc_blocked"]), (2, 1))
                recipients = (await session.execute(select(BatchRecipient).order_by(BatchRecipient.phone))).scalars().all()
                leads = (await session.execute(select(Lead))).scalars().all()
                self.assertEqual(recipients[0].status, BatchRecipientStatus.DNC_BLOCKED.value)
                self.assertIsNone(recipients[0].lead_id)
                self.assertIsNotNone(recipients[1].lead_id)
                self.assertEqual(len(leads), 1)
        self.assertEqual(batch_eval.await_count, 1)
        self.assertEqual(batch_eval.await_args.kwargs["environment_id"], self.f.env)
        self.assertEqual(batch_eval.await_args.args[1], self.f.tenant)


if __name__ == "__main__":
    unittest.main()
