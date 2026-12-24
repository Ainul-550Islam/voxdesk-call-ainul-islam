"""Disposable PostgreSQL smoke: synthetic schema and superuser, not RLS evidence."""
import os
import unittest
import uuid
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.db.models import Call, CallStatus, Turn
from app.services.conductor_investigate_service import CallFilter, investigate_calls


@unittest.skipUnless(os.getenv("VOXDESK_TEST_POSTGRES_URL"), "requires disposable PostgreSQL")
class PreviewPostgresTests(unittest.IsolatedAsyncioTestCase):
    async def test_scoped_sample_and_evidence(self):
        engine = create_async_engine(os.environ["VOXDESK_TEST_POSTGRES_URL"])
        schema = "voxdesk_conductor_" + uuid.uuid4().hex[:16]
        tenant, other, env, a, b = (uuid.uuid4() for _ in range(5))
        try:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
                await conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
                for ddl in ("CREATE TABLE tenants(id uuid PRIMARY KEY)",
                            "CREATE TABLE environments(id uuid PRIMARY KEY, tenant_id uuid NOT NULL, UNIQUE(tenant_id,id))",
                            "CREATE TABLE leads(id uuid PRIMARY KEY)", "CREATE TABLE agents(id uuid PRIMARY KEY)",
                            "CREATE TABLE agent_versions(id uuid PRIMARY KEY)"):
                    await conn.exec_driver_sql(ddl)
                await conn.run_sync(Call.__table__.create)
                await conn.run_sync(Turn.__table__.create)
                await conn.exec_driver_sql(f"INSERT INTO tenants(id) VALUES ('{tenant}'), ('{other}')")
                await conn.exec_driver_sql(f"INSERT INTO environments(id,tenant_id) VALUES ('{env}','{tenant}')")
                await conn.execute(insert(Call.__table__), [dict(id=a, tenant_id=tenant, environment_id=env, call_sid=str(a), from_number="+12025550101", to_number="+12025550102", status=CallStatus.FAILED, failure_reason="busy"),
                                                           dict(id=b, tenant_id=tenant, environment_id=env, call_sid=str(b), from_number="+12025550103", to_number="+12025550104", status=CallStatus.FAILED, failure_reason="no_answer")])
            async with engine.connect() as conn:
                await conn.exec_driver_sql(f'SET search_path TO "{schema}"')
                async with async_sessionmaker(bind=conn, expire_on_commit=False)() as session:
                    async def fake_model(_):
                        return {"claims": [{"text": "The selected call was busy.", "call_ids": [str(a)]}]}
                    result = await investigate_calls(session, CallFilter(tenant, env), summarizer=fake_model)
                    self.assertEqual(result["sample_count"], 2)
                    self.assertEqual(result["model_claims"][0]["call_ids"], [str(a)])
                    other_result = await investigate_calls(session, CallFilter(other, env))
                    self.assertEqual(other_result["sample_count"], 0)
        finally:
            async with engine.begin() as conn:
                await conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            await engine.dispose()
