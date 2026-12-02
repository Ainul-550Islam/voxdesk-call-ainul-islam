import unittest
from sqlalchemy import event
from app.api import batch_call_routes as routes
from tests.campaign.batch_ingest_fixture import RouteFixture


class BatchQueryBudgetTruthTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await RouteFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_end_to_end_ingestion_still_exceeds_five_statements(self):
        statements = []
        def count(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)
        event.listen(self.f.engine.sync_engine, "before_cursor_execute", count)
        try:
            async with self.f.sessions() as session:
                request = routes.BatchAddRecipients(recipients=[routes.RecipientInput(phone="+12025550123"),
                                                               routes.RecipientInput(phone="+12025550124"),
                                                               routes.RecipientInput(phone="+12025550125")])
                result = await routes.add_recipients(self.f.batch_id, request, ctx=self.f.ctx, session=session)
                self.assertEqual(result["added"], 3)
        finally:
            event.remove(self.f.engine.sync_engine, "before_cursor_execute", count)
        # Actual route still performs row inserts and other queries; counting
        # only the DNC function would hide this unmet full-ingest requirement.
        self.assertGreater(len(statements), 5)


if __name__ == "__main__":
    unittest.main()
