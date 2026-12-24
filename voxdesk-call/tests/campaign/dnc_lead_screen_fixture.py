"""Small SQLite fixture for draft screening integration tests; no RLS or HTTP."""
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import insert, text

from app.db.contact_center_v2_models import DialerContact
from app.db.enterprise_models import DncEntry
from app.db.models import Lead, LeadStatus
from app.leads.models import LeadIdentity
from tests.campaign.dnc_batch_fixture import build_fixture


class ScreenFixture:
    async def start(self):
        self.engine, self.sessions, self.ids = await build_fixture()
        self.tenant, self.env = self.ids["t"], self.ids["e1"]
        self.campaign_id, self.policy_id = uuid.uuid4(), uuid.uuid4()
        self.policy = SimpleNamespace(
            id=self.policy_id, tenant_id=self.tenant, environment_id=self.env,
            campaign_id=self.campaign_id, mode="preview", consent_required=True,
            dnc_scrubbed_at=None, dnc_scrub_version="", prepared_lead_count=0,
            updated_at=None,
        )
        self.campaign = SimpleNamespace(id=self.campaign_id, tenant_id=self.tenant,
                                        environment_id=self.env)
        async with self.engine.begin() as conn:
            await conn.execute(text("CREATE TABLE environments (id CHAR(32) PRIMARY KEY, tenant_id CHAR(32), status VARCHAR(32))"))
            await conn.execute(text("INSERT INTO environments VALUES (:id, :tenant, 'active')"),
                               {"id": self.env.hex, "tenant": self.tenant.hex})
            for table in (DialerContact.__table__, LeadIdentity.__table__):
                await conn.run_sync(lambda c, t=table: t.create(c))
        self.campaign_patch = patch("app.contact_center_v2.policy.campaign_for", new=AsyncMock(return_value=self.campaign))
        self.campaign_patch.start()
        return self

    async def add_lead(self, number, *, status=LeadStatus.NEW, timezone="America/New_York"):
        lead_id = uuid.uuid4()
        async with self.engine.begin() as conn:
            await conn.execute(insert(Lead.__table__), dict(
                id=lead_id, tenant_id=self.tenant, environment_id=self.env,
                campaign_id=self.campaign_id, phone=number, status=status,
                custom_fields={"timezone": timezone},
            ))
        return lead_id

    async def add_dnc(self, number):
        async with self.engine.begin() as conn:
            await conn.execute(insert(DncEntry.__table__), dict(
                id=uuid.uuid4(), tenant_id=self.tenant, phone=number,
                reason="opt_out", source="fixture",
            ))

    async def close(self):
        self.campaign_patch.stop()
        await self.engine.dispose()
