"""Synthetic SQLite call fixture; foreign-key/RLS and real auth are not exercised."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from app.db.models import Call, CallStatus, Turn


async def fixture():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    tenant, other_tenant, env, other_env, agent, a, b, c, d = (uuid.uuid4() for _ in range(9))
    async with engine.begin() as conn:
        for table in (Call.__table__, Turn.__table__):
            await conn.run_sync(lambda c, t=table: t.create(c))
        for cid, t, e, reason, outcome in (
            (a, tenant, env, "busy", "sales"), (b, tenant, env, "no-answer", "sales"),
            (c, tenant, other_env, "busy", "sales"), (d, other_tenant, env, "busy", "sales"),
        ):
            await conn.execute(insert(Call.__table__), dict(
                id=cid, tenant_id=t, environment_id=e, call_sid=str(cid),
                from_number="+12025550101", to_number="+12025550102",
                status=CallStatus.FAILED, intent=outcome, failure_reason=reason,
                agent_id=agent, started_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
                summary="A private person called from +12025550102",
            ))
    return engine, async_sessionmaker(engine, expire_on_commit=False), {
        "tenant": tenant, "other_tenant": other_tenant, "env": env, "other_env": other_env,
        "agent": agent, "a": a, "b": b, "c": c, "d": d,
    }
