import unittest
from unittest.mock import AsyncMock, patch
from sqlalchemy import select
from app.api import batch_call_routes as routes
from app.db.enterprise_models import BatchRecipient, BatchRecipientStatus
from app.telephony import dnc
from tests.campaign.batch_ingest_fixture import RouteFixture


class BatchCreateDncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await RouteFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_create_dedup_and_single_screen(self):
        original = dnc.evaluate_dnc_many
        with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(wraps=original)) as evaluator:
            async with self.f.sessions() as session:
                result = await routes.create_batch_call(routes.BatchCallCreate(name="created", agent_id="agent",
                     environment_id=self.f.env, recipients=[routes.RecipientInput(phone="+12025550123"),
                     routes.RecipientInput(phone="2025550123"), routes.RecipientInput(phone="+12025550124")]),
                     ctx=self.f.ctx, session=session, x_idempotency_key=None)
                self.assertEqual((result.total_recipients, result.failed_recipients), (2, 1))
                rows = (await session.execute(select(BatchRecipient))).scalars().all()
                self.assertEqual(sum(r.status == BatchRecipientStatus.DNC_BLOCKED.value for r in rows), 1)
        self.assertEqual(evaluator.await_count, 1)
        self.assertEqual(len(evaluator.await_args.args[2]), 2)


if __name__ == "__main__":
    unittest.main()
