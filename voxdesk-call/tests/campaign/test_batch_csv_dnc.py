import unittest
from unittest.mock import AsyncMock, patch
from app.api import batch_call_routes as routes
from app.telephony import dnc
from tests.campaign.batch_ingest_fixture import RouteFixture


class BatchCsvDncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await RouteFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_csv_delegates_to_batched_add(self):
        original = dnc.evaluate_dnc_many
        with patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(wraps=original)) as evaluator:
            async with self.f.sessions() as session:
                request = routes.CsvImportRequest(csv_content="phone,name\n+12025550123,A\n+12025550124,B\n")
                result = await routes.import_recipients_csv(self.f.batch_id, request, ctx=self.f.ctx, session=session)
                self.assertEqual((result["added"], result["dnc_blocked"]), (2, 1))
        self.assertEqual(evaluator.await_count, 1)


if __name__ == "__main__":
    unittest.main()
