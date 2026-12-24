import unittest
from unittest.mock import AsyncMock, patch
from sqlalchemy import select
from app.api import batch_call_routes as routes
from app.db.enterprise_models import BatchRecipient
from app.telephony import dnc
from tests.campaign.batch_ingest_fixture import RouteFixture


class BatchDncFailureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await RouteFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_provider_failure_or_missing_result_creates_no_recipients(self):
        request = routes.BatchAddRecipients(recipients=[routes.RecipientInput(phone="+12025550123")])
        for evaluator in (AsyncMock(side_effect=RuntimeError("offline")), AsyncMock(return_value={})):
            with patch.object(dnc, "evaluate_dnc_many", new=evaluator):
                async with self.f.sessions() as session:
                    with self.assertRaises((RuntimeError, ValueError)):
                        await routes.add_recipients(self.f.batch_id, request, ctx=self.f.ctx, session=session)
                    await session.rollback()
                async with self.f.sessions() as session:
                    rows = (await session.execute(select(BatchRecipient))).scalars().all()
                    self.assertEqual(rows, [])

    async def test_disabled_flag_preserves_legacy_ingestion_behavior(self):
        with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(side_effect=AssertionError("must not run"))) as evaluator:
            async with self.f.sessions() as session:
                payload = routes.BatchAddRecipients(recipients=[routes.RecipientInput(phone="+12025550123")], check_dnc=False)
                result = await routes.add_recipients(self.f.batch_id, payload, ctx=self.f.ctx, session=session)
                self.assertEqual((result["added"], result["dnc_blocked"]), (1, 0))
            self.assertEqual(evaluator.await_count, 0)


if __name__ == "__main__":
    unittest.main()
