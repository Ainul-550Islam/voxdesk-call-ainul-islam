"""Opt-in minimal PostgreSQL route-function smoke test; not an API/RLS test."""
import os
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import insert, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.api import batch_call_routes as routes
from app.db.enterprise_models import BatchCall, BatchRecipient, CallPolicy, DncEntry
from app.db.models import Lead
from app.leads.models import LeadConsent
from app.telephony import dnc


@unittest.skipUnless(os.getenv("VOXDESK_TEST_POSTGRES_URL"), "requires disposable PostgreSQL URL")
class PostgresBatchRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_add_batched_dnc_on_postgres(self):
        engine = create_async_engine(os.environ["VOXDESK_TEST_POSTGRES_URL"])
        schema = "voxdesk_route_" + uuid.uuid4().hex[:16]
        tenant, env, campaign_id, batch_id = (uuid.uuid4() for _ in range(4))
        campaign = SimpleNamespace(id=campaign_id, tenant_id=tenant, environment_id=env)
        ctx = SimpleNamespace(tenant_id=tenant, user_id=uuid.uuid4())
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
                await conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
                await conn.exec_driver_sql("CREATE TABLE tenants (id uuid PRIMARY KEY)")
                await conn.exec_driver_sql("CREATE TABLE environments (id uuid PRIMARY KEY, tenant_id uuid NOT NULL, status varchar(32), UNIQUE(tenant_id,id))")
                await conn.exec_driver_sql("CREATE TABLE campaigns (id uuid PRIMARY KEY)")
                for table in (Lead.__table__, BatchCall.__table__, BatchRecipient.__table__, DncEntry.__table__, LeadConsent.__table__, CallPolicy.__table__):
                    await conn.run_sync(lambda c, t=table: t.create(c))
                await conn.execute(text("INSERT INTO tenants(id) VALUES (:id)"), {"id": tenant})
                await conn.execute(text("INSERT INTO environments(id,tenant_id,status) VALUES (:id,:tenant,'active')"), {"id": env, "tenant": tenant})
                await conn.execute(text("INSERT INTO campaigns(id) VALUES (:id)"), {"id": campaign_id})
                await conn.execute(insert(BatchCall.__table__), dict(id=batch_id, tenant_id=tenant, environment_id=env, name="batch", agent_id="agent"))
                await conn.execute(insert(DncEntry.__table__), dict(id=uuid.uuid4(), tenant_id=tenant, phone="(202) 555-0123", reason="opt_out", source="test"))
            async with engine.connect() as conn:
                await conn.exec_driver_sql(f'SET search_path TO "{schema}"')
                original = dnc.evaluate_dnc_many
                with patch.object(routes, "enforce_tenant_rate_limit", new=AsyncMock()), \
                     patch.object(routes, "record_enterprise_audit", new=AsyncMock()), \
                     patch.object(routes, "_ensure_backing_campaign", new=AsyncMock(return_value=campaign)), \
                     patch.object(dnc, "evaluate_dnc_many", new=AsyncMock(wraps=original)) as evaluator:
                    async with async_sessionmaker(bind=conn, expire_on_commit=False)() as session:
                        payload = routes.BatchAddRecipients(recipients=[routes.RecipientInput(phone="+12025550123"), routes.RecipientInput(phone="+12025550124")])
                        result = await routes.add_recipients(batch_id, payload, ctx=ctx, session=session)
                        self.assertEqual((result["added"], result["dnc_blocked"]), (2, 1))
                        rows = (await session.execute(select(BatchRecipient).order_by(BatchRecipient.phone))).scalars().all()
                        self.assertIsNone(rows[0].lead_id)
                        self.assertIsNotNone(rows[1].lead_id)
                    self.assertEqual(evaluator.await_count, 1)
        finally:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            await engine.dispose()


if __name__ == "__main__":
    unittest.main()
