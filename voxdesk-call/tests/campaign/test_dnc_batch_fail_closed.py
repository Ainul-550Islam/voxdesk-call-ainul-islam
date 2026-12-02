import unittest
import uuid
from app.telephony.dnc import evaluate_dnc_many
from app.telephony.dnc_batch_legacy import DncBatchLimitExceeded
from tests.campaign.dnc_batch_fixture import build_fixture


class BatchFailureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine, self.sessions, self.ids = await build_fixture()

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_limits_raise_not_partial_pass(self):
        async with self.sessions() as session:
            with self.assertRaises(DncBatchLimitExceeded):
                await evaluate_dnc_many(session, self.ids["t"], ["+12025550123"], max_rows=1)
            with self.assertRaises(ValueError):
                await evaluate_dnc_many(session, self.ids["t"], ["+12025550123"] * 10001)
            with self.assertRaises(ValueError):
                await evaluate_dnc_many(session, self.ids["t"], ["+12025550123"], lead_ids={"other": uuid.uuid4()})
            with self.assertRaises(ValueError):
                await evaluate_dnc_many(session, self.ids["t"], [None])

    async def test_database_errors_propagate(self):
        async with self.sessions() as session:
            await self.engine.dispose()
            with self.assertRaises(Exception):
                await evaluate_dnc_many(session, self.ids["t"], ["+12025550123"])


if __name__ == "__main__":
    unittest.main()
