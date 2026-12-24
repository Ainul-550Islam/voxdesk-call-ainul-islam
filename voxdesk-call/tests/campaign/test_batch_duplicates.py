import unittest
from fastapi import HTTPException
from sqlalchemy import select
from unittest.mock import AsyncMock, patch
from app.api import batch_call_routes as routes
from app.db.enterprise_models import BatchRecipient
from app.telephony import dnc
from tests.campaign.batch_ingest_fixture import RouteFixture


class BatchDuplicateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await RouteFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_skip_same_normalized_input(self):
        async with self.f.sessions() as session:
            payload = routes.BatchAddRecipients(recipients=[routes.RecipientInput(phone="+12025550124"), routes.RecipientInput(phone="2025550124")])
            result = await routes.add_recipients(self.f.batch_id, payload, ctx=self.f.ctx, session=session)
            self.assertEqual((result["added"], result["skipped"], result["total_recipients"]), (1, 1, 1))

    async def test_duplicate_rejected_before_screen_and_writes(self):
        payload = routes.BatchAddRecipients(skip_duplicates=False, recipients=[routes.RecipientInput(phone="+12025550124"), routes.RecipientInput(phone="2025550124")])
        with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock()) as evaluator:
            async with self.f.sessions() as session:
                with self.assertRaises(HTTPException) as exc:
                    await routes.add_recipients(self.f.batch_id, payload, ctx=self.f.ctx, session=session)
                self.assertEqual(exc.exception.status_code, 409)
                await session.rollback()
                self.assertEqual((await session.execute(select(BatchRecipient))).scalars().all(), [])
            self.assertEqual(evaluator.await_count, 0)


if __name__ == "__main__":
    unittest.main()
