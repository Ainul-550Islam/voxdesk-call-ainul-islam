import os
import unittest
import uuid
from sqlalchemy import event, insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.db.enterprise_models import CallPolicy, DncEntry
from app.db.models import Lead, LeadStatus
from app.leads.models import LeadConsent
from app.telephony.dnc import evaluate_dnc_many
from tests.campaign.dnc_batch_fixture import build_fixture


class BatchQueryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine, self.sessions, self.ids = await build_fixture()

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_10000_input_numbers_use_four_selects_on_small_fixture(self):
        phones = [f"+1202{n:07d}" for n in range(10_000)]
        statements = []
        def count(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)
        event.listen(self.engine.sync_engine, "before_cursor_execute", count)
        try:
            async with self.sessions() as session:
                results = await evaluate_dnc_many(session, self.ids["t"], phones, environment_id=self.ids["e1"])
        finally:
            event.remove(self.engine.sync_engine, "before_cursor_execute", count)
        self.assertEqual(len(results), 10_000)
        self.assertEqual(len(statements), 4)
        self.assertTrue(all(s.lstrip().upper().startswith("SELECT") for s in statements))

    async def test_empty_batch_issues_no_query(self):
        statements = []
        def count(*args):
            statements.append(1)
        event.listen(self.engine.sync_engine, "before_cursor_execute", count)
        try:
            async with self.sessions() as session:
                self.assertEqual(await evaluate_dnc_many(session, self.ids["t"], []), {})
        finally:
            event.remove(self.engine.sync_engine, "before_cursor_execute", count)
        self.assertEqual(statements, [])


@unittest.skipUnless(os.getenv("VOXDESK_TEST_POSTGRES_URL"), "requires disposable PostgreSQL URL")
class PostgresBatchQueryTests(unittest.IsolatedAsyncioTestCase):
    async def test_10000_inputs_four_selects_on_small_postgres_fixture(self):
        engine = create_async_engine(os.environ["VOXDESK_TEST_POSTGRES_URL"])
        schema = "voxdesk_batch_" + uuid.uuid4().hex[:16]
        tenant, env = uuid.uuid4(), uuid.uuid4()
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
                await conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
                await conn.exec_driver_sql("CREATE TABLE tenants (id uuid PRIMARY KEY)")
                await conn.exec_driver_sql("CREATE TABLE environments (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, UNIQUE (tenant_id, id))")
                await conn.exec_driver_sql("CREATE TABLE campaigns (id uuid PRIMARY KEY)")
                for table in (Lead.__table__, DncEntry.__table__, LeadConsent.__table__, CallPolicy.__table__):
                    await conn.run_sync(lambda c, t=table: t.create(c))
                await conn.execute(text("INSERT INTO tenants(id) VALUES (:id)"), {"id": tenant})
                await conn.execute(text("INSERT INTO environments(id, tenant_id) VALUES (:id,:tenant)"), {"id": env, "tenant": tenant})
                await conn.execute(insert(Lead.__table__), dict(id=uuid.uuid4(), tenant_id=tenant, environment_id=env,
                                                               phone="+12020000001", phone_e164="+12020000001", status=LeadStatus.DNC))
                phones = [f"+1202{n:07d}" for n in range(10_000)]
                statements = []
                def count(conn, cursor, statement, parameters, context, executemany):
                    statements.append(statement)
                event.listen(engine.sync_engine, "before_cursor_execute", count)
                try:
                    async with async_sessionmaker(bind=conn, expire_on_commit=False)() as session:
                        result = await evaluate_dnc_many(session, tenant, phones, environment_id=env)
                finally:
                    event.remove(engine.sync_engine, "before_cursor_execute", count)
                self.assertEqual(len(statements), 4)
                self.assertEqual(len(result), 10_000)
                self.assertTrue(result["+12020000001"].lead_dnc)
        finally:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            await engine.dispose()


if __name__ == "__main__":
    unittest.main()
