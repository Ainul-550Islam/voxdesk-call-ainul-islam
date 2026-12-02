"""Budget truth: batching DNC does not make total preparation constant-query."""
import unittest
from sqlalchemy import event
from app.contact_center_v2.policy import prepare_contacts
from tests.campaign.dnc_lead_screen_fixture import ScreenFixture


class PrepareBudgetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.f = await ScreenFixture().start()

    async def asyncTearDown(self):
        await self.f.close()

    async def test_preparation_has_more_than_five_statements(self):
        for number in ("+12025550144", "+12025550145", "+12025550146"):
            await self.f.add_lead(number)
        statements = []
        def count(_conn, _cursor, statement, _parameters, _context, _executemany):
            statements.append(statement)
        event.listen(self.f.engine.sync_engine, "before_cursor_execute", count)
        try:
            async with self.f.sessions() as session:
                result = await prepare_contacts(session, self.f.policy)
        finally:
            event.remove(self.f.engine.sync_engine, "before_cursor_execute", count)
        self.assertEqual(result["leads"], 3)
        self.assertGreater(len(statements), 5)
