import unittest
import uuid
import os
from sqlalchemy import event, insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.db.enterprise_models import CallPolicy, DncEntry
from app.db.models import Lead, LeadStatus
from app.leads.models import LeadConsent
from app.telephony.dnc_indexed_shadow import observe_batch


class IndexedShadowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        async with self.engine.begin() as conn:
            for table in (Lead.__table__, DncEntry.__table__, LeadConsent.__table__, CallPolicy.__table__):
                await conn.run_sync(lambda c, t=table: t.create(c))
        self.tenant, self.other, self.env, self.other_env = [uuid.uuid4() for _ in range(4)]
        self.lead, self.lead2 = uuid.uuid4(), uuid.uuid4()
        async with self.engine.begin() as conn:
            await conn.execute(insert(Lead.__table__), [
                dict(id=self.lead, tenant_id=self.tenant, environment_id=self.env, phone="+12025550123", phone_e164="+12025550123", status=LeadStatus.NEW),
                dict(id=self.lead2, tenant_id=self.tenant, environment_id=self.other_env, phone="+12025550124", phone_e164="+12025550124", status=LeadStatus.DNC),
            ])
            await conn.execute(insert(LeadConsent.__table__), [
                dict(id=uuid.uuid4(), tenant_id=self.tenant, environment_id=self.env, lead_id=self.lead, channel="voice", decision="denied", version=1),
                dict(id=uuid.uuid4(), tenant_id=self.tenant, environment_id=self.env, lead_id=self.lead, channel="voice", decision="granted", version=2),
            ])
            await conn.execute(insert(DncEntry.__table__), [
                dict(id=uuid.uuid4(), tenant_id=self.tenant, phone="+12025550125"),
                dict(id=uuid.uuid4(), tenant_id=self.tenant, phone="(202) 555-0126"),
                dict(id=uuid.uuid4(), tenant_id=self.other, phone="+12025550123"),
            ])
            await conn.execute(insert(CallPolicy.__table__), dict(id=uuid.uuid4(), tenant_id=self.tenant, agent_id="agent", policy_type="dnc", config={"blocked_prefixes": ["+44"]}, is_enabled=True))
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_four_queries_scope_latest_consent_and_false_negative(self):
        counter = []
        def count(*args):
            counter.append(1)
        event.listen(self.engine.sync_engine, "before_cursor_execute", count)
        async with self.sessions() as session:
            result = await observe_batch(session, self.tenant, ["2025550123", "+12025550124", "+12025550125", "+12025550126", "+442079460958"], environment_id=self.env, agent_id="agent")
        event.remove(self.engine.sync_engine, "before_cursor_execute", count)
        self.assertEqual(len(counter), 4)
        self.assertFalse(result["+12025550123"].observed_block)  # later consent grants
        self.assertFalse(result["+12025550124"].observed_block)  # other environment
        self.assertTrue(result["+12025550125"].dnc_entry)
        self.assertFalse(result["+12025550126"].observed_block)  # unsafe legacy-format false negative
        self.assertTrue(result["+442079460958"].policy_blocked)
        self.assertNotIn("+12025550125", repr(result["+12025550125"]))

    async def test_tenant_wide_environment_and_invalid(self):
        async with self.sessions() as session:
            result = await observe_batch(session, self.tenant, ["+12025550124", "+12025550124"], environment_id=None)
            self.assertTrue(result["+12025550124"].lead_dnc)
            self.assertEqual(len(result), 1)
            self.assertEqual(await observe_batch(session, self.tenant, [], environment_id=self.env), {})
            with self.assertRaises(ValueError):
                await observe_batch(session, self.tenant, ["sip:agent"], environment_id=self.env)


@unittest.skipUnless(os.getenv("VOXDESK_TEST_POSTGRES_URL"), "requires disposable PostgreSQL URL")
class PostgresShadowTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_postgres_queries_with_minimal_schema(self):
        engine = create_async_engine(os.environ["VOXDESK_TEST_POSTGRES_URL"])
        schema = "voxdesk_shadow_" + uuid.uuid4().hex[:16]
        tenant, other, env, lead = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
                await conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
                await conn.exec_driver_sql("CREATE TABLE leads (id uuid PRIMARY KEY, tenant_id uuid, environment_id uuid, phone_e164 varchar(32), status varchar(32))")
                await conn.exec_driver_sql("CREATE TABLE dnc_entries (id uuid PRIMARY KEY, tenant_id uuid, phone varchar(32))")
                await conn.exec_driver_sql("CREATE TABLE lead_consents (id uuid PRIMARY KEY, tenant_id uuid, environment_id uuid, lead_id uuid, channel varchar(16), decision varchar(16), version integer)")
                await conn.exec_driver_sql("CREATE TABLE call_policies (id uuid PRIMARY KEY, tenant_id uuid, agent_id varchar(80), policy_type varchar(32), config json, is_enabled boolean)")
                await conn.execute(text("INSERT INTO leads VALUES (:id,:tenant,:env,'+12025550123','NEW')"), dict(id=lead, tenant=tenant, env=env))
                await conn.execute(text("INSERT INTO lead_consents VALUES (:id,:tenant,:env,:lead,'voice','denied',1)"), dict(id=uuid.uuid4(), tenant=tenant, env=env, lead=lead))
                await conn.execute(text("INSERT INTO dnc_entries VALUES (:id,:tenant,'+12025550124')"), dict(id=uuid.uuid4(), tenant=other))
                counter = []
                def count(*args):
                    counter.append(1)
                event.listen(engine.sync_engine, "before_cursor_execute", count)
                try:
                    async with async_sessionmaker(bind=conn)() as session:
                        result = await observe_batch(session, tenant, ["+12025550123", "+12025550124"], environment_id=env)
                finally:
                    event.remove(engine.sync_engine, "before_cursor_execute", count)
                self.assertEqual(len(counter), 4)
                self.assertTrue(result["+12025550123"].consent_denied)
                self.assertFalse(result["+12025550124"].dnc_entry)
        finally:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            await engine.dispose()


if __name__ == "__main__":
    unittest.main()
