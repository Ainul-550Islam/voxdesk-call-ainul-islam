"""Opt-in disposable PostgreSQL smoke test; not RLS, HTTP or scale evidence."""
import os
import unittest
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.contact_center_v2.policy import prepare_contacts
from app.db.contact_center_v2_models import DialerContact
from app.db.enterprise_models import CallPolicy, DncEntry
from app.db.models import Lead, LeadStatus
from app.leads.models import LeadConsent, LeadIdentity
from app.telephony import dnc
from app.telephony.outbound import next_callable_leads


@unittest.skipUnless(os.getenv("VOXDESK_TEST_POSTGRES_URL"), "requires disposable PostgreSQL")
class PostgresLeadScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_prepare_and_queue(self):
        engine = create_async_engine(os.environ["VOXDESK_TEST_POSTGRES_URL"])
        schema = "voxdesk_screen_" + uuid.uuid4().hex[:16]
        tenant, env, campaign_id, policy_id, a, b = (uuid.uuid4() for _ in range(6))
        campaign = SimpleNamespace(id=campaign_id, tenant_id=tenant, environment_id=env)
        policy = SimpleNamespace(id=policy_id, tenant_id=tenant, environment_id=env,
                                 campaign_id=campaign_id, mode="preview", consent_required=True,
                                 dnc_scrubbed_at=None, dnc_scrub_version="", prepared_lead_count=0, updated_at=None)
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
                await conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
                for ddl in (
                    "CREATE TABLE tenants (id uuid PRIMARY KEY)",
                    "CREATE TABLE environments (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, status varchar(32), UNIQUE(tenant_id,id))",
                    "CREATE TABLE campaigns (id uuid PRIMARY KEY)",
                    "CREATE TABLE users (id uuid PRIMARY KEY)",
                    "CREATE TABLE cc2_dialer_policies (id uuid PRIMARY KEY)",
                ):
                    await conn.exec_driver_sql(ddl)
                for table in (Lead.__table__, DncEntry.__table__, LeadConsent.__table__, CallPolicy.__table__, LeadIdentity.__table__, DialerContact.__table__):
                    await conn.run_sync(lambda c, t=table: t.create(c))
                for table, values in (("tenants", {"id": tenant}), ("campaigns", {"id": campaign_id}), ("cc2_dialer_policies", {"id": policy_id})):
                    await conn.execute(text(f"INSERT INTO {table}(id) VALUES (:id)"), values)
                await conn.execute(text("INSERT INTO environments(id,tenant_id,status) VALUES (:id,:tenant,'active')"), {"id": env, "tenant": tenant})
                await conn.execute(insert(Lead.__table__), [dict(
                    id=i, tenant_id=tenant, environment_id=env, campaign_id=campaign_id,
                    phone=p, status=LeadStatus.NEW, custom_fields={"timezone": "America/New_York"},
                ) for i, p in ((a, "+12025550144"), (b, "+12025550145"))])
                await conn.execute(insert(DncEntry.__table__), dict(id=uuid.uuid4(), tenant_id=tenant, phone="(202) 555-0145", reason="opt_out", source="test"))
                await conn.execute(insert(LeadConsent.__table__), [dict(
                    id=uuid.uuid4(), tenant_id=tenant, environment_id=env, lead_id=i,
                    channel="voice", decision="granted", version=1, source="signed", recorded_at=datetime.now(timezone.utc),
                ) for i in (a, b)])
            async with engine.connect() as conn:
                await conn.exec_driver_sql(f'SET search_path TO "{schema}"')
                async with async_sessionmaker(bind=conn, expire_on_commit=False)() as session:
                    with patch("app.contact_center_v2.policy.campaign_for", new=AsyncMock(return_value=campaign)), \
                         patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(wraps=dnc.evaluate_dnc_many)) as fn:
                        counts = await prepare_contacts(session, policy)
                        self.assertEqual(counts, {"leads": 2, "eligible": 1, "blocked": 1})
                        contacts = {row.lead_id: row for row in (await session.execute(select(DialerContact))).scalars()}
                        self.assertEqual((contacts[a].state, contacts[b].state), ("eligible", "blocked"))
                        queue = await next_callable_leads(session, SimpleNamespace(id=tenant, max_call_attempts=3), campaign)
                        self.assertEqual([lead.id for lead in queue], [a])
                        self.assertEqual(fn.await_count, 2)
        finally:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            await engine.dispose()
