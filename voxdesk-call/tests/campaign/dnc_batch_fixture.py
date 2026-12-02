"""Synthetic SQLite fixture for legacy DNC batch tests; no external calls."""
from __future__ import annotations

import uuid

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.enterprise_models import CallPolicy, DncEntry
from app.db.models import Lead, LeadStatus
from app.leads.models import LeadConsent


async def build_fixture():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for table in (Lead.__table__, DncEntry.__table__, LeadConsent.__table__, CallPolicy.__table__):
            await conn.run_sync(lambda c, t=table: t.create(c))
    t, t2, e1, e2 = (uuid.uuid4() for _ in range(4))
    a, b, c, other = (uuid.uuid4() for _ in range(4))
    async with engine.begin() as conn:
        await conn.execute(insert(Lead.__table__), [
            dict(id=a, tenant_id=t, environment_id=e1, phone="(202) 555-0123", phone_e164="+12025550123", status=LeadStatus.NEW),
            dict(id=b, tenant_id=t, environment_id=e1, phone="2025550124", phone_e164="+12025550124", status=LeadStatus.DNC),
            dict(id=c, tenant_id=t, environment_id=e2, phone="2025550125", phone_e164="+12025550125", status=LeadStatus.DNC),
            dict(id=other, tenant_id=t2, environment_id=e1, phone="+12025550128", phone_e164="+12025550128", status=LeadStatus.DNC),
        ])
        await conn.execute(insert(LeadConsent.__table__), [
            dict(id=uuid.uuid4(), tenant_id=t, environment_id=e1, lead_id=a, channel="voice", decision="denied", version=1),
            dict(id=uuid.uuid4(), tenant_id=t, environment_id=e1, lead_id=a, channel="voice", decision="granted", version=2),
            dict(id=uuid.uuid4(), tenant_id=t, environment_id=e1, lead_id=b, channel="voice", decision="denied", version=1),
        ])
        await conn.execute(insert(DncEntry.__table__), [
            dict(id=uuid.uuid4(), tenant_id=t, phone="(202) 555-0126", reason="legacy", source="test"),
            dict(id=uuid.uuid4(), tenant_id=t, phone="2025550127", reason="legacy", source="test"),
            dict(id=uuid.uuid4(), tenant_id=t, phone="+12025550127", reason="exact", source="test"),
            dict(id=uuid.uuid4(), tenant_id=t2, phone="+12025550129", reason="other", source="test"),
        ])
        await conn.execute(insert(CallPolicy.__table__), [
            dict(id=uuid.uuid4(), tenant_id=t, agent_id="agent-a", policy_type="dnc", config={"blocked_prefixes": ["+44"]}, is_enabled=True),
            dict(id=uuid.uuid4(), tenant_id=t, agent_id="agent-b", policy_type="dnc", config={"blocked_numbers": ["+12025550130"]}, is_enabled=True),
            dict(id=uuid.uuid4(), tenant_id=t, agent_id="", policy_type="dnc", config={"phones": ["+12025550131"]}, is_enabled=False),
        ])
    return engine, async_sessionmaker(engine, expire_on_commit=False), {"t": t, "t2": t2, "e1": e1, "e2": e2, "a": a, "b": b, "c": c, "other": other}
