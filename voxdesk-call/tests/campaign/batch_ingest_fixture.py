"""Minimal SQLite route-function fixture. Auth, audit and campaign are mocked."""
from __future__ import annotations

from types import SimpleNamespace
import uuid
from unittest.mock import AsyncMock, patch

from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import batch_call_routes as routes
from app.db.enterprise_models import BatchCall, BatchRecipient, CallPolicy, DncEntry
from app.db.models import Lead
from app.leads.models import LeadConsent


class RouteFixture:
    async def start(self):
        self.engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.tenant, self.env, self.campaign_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
        self.ctx = SimpleNamespace(tenant_id=self.tenant, user_id=uuid.uuid4())
        self.campaign = SimpleNamespace(id=self.campaign_id, tenant_id=self.tenant, environment_id=self.env)
        async with self.engine.begin() as conn:
            await conn.execute(text("CREATE TABLE environments (id CHAR(32) PRIMARY KEY, tenant_id CHAR(32), status VARCHAR(32))"))
            await conn.execute(text("INSERT INTO environments VALUES (:id, :tenant, 'active')"),
                               {"id": self.env.hex, "tenant": self.tenant.hex})
            for table in (Lead.__table__, BatchCall.__table__, BatchRecipient.__table__, DncEntry.__table__, LeadConsent.__table__, CallPolicy.__table__):
                await conn.run_sync(lambda c, t=table: t.create(c))
            await conn.execute(insert(DncEntry.__table__), dict(id=uuid.uuid4(), tenant_id=self.tenant,
                                                                 phone="(202) 555-0123", reason="opt_out", source="test"))
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.patches = [patch.object(routes, "enforce_tenant_rate_limit", new=AsyncMock()),
                        patch.object(routes, "record_enterprise_audit", new=AsyncMock()),
                        patch.object(routes, "_ensure_backing_campaign", new=AsyncMock(return_value=self.campaign))]
        for patcher in self.patches:
            patcher.start()
        async with self.sessions() as session:
            batch = BatchCall(tenant_id=self.tenant, environment_id=self.env, name="batch", agent_id="agent")
            session.add(batch)
            await session.commit()
            self.batch_id = batch.id
        return self

    async def close(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        await self.engine.dispose()
