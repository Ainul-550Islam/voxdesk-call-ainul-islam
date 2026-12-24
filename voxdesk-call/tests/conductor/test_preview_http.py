"""HTTP serialization/mount smoke with dependency and membership overrides, not auth proof."""
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import insert
from app.api import conductor_preview_routes, conductor_routes
from app.auth.dependencies import TenantContext
from app.db.models import Environment, UserRole
from app.db.session import get_session
from tests.conductor.conductor_preview_fixture import fixture


class PreviewHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine, self.sessions, self.ids = await fixture()
        async with self.engine.begin() as conn:
            await conn.run_sync(Environment.__table__.create)
            await conn.execute(insert(Environment.__table__), dict(id=self.ids["env"], tenant_id=self.ids["tenant"], name="prod", slug="prod", kind="production", status="active"))
        self.ctx = TenantContext(user=SimpleNamespace(id=uuid.uuid4(), role=UserRole.OWNER), tenant=SimpleNamespace(id=self.ids["tenant"], organization_id=None))
        self.app = FastAPI()
        self.app.include_router(conductor_routes.router)
        for route in self.app.routes:
            if getattr(route, "path", "") in {"/api/v1/conductor/investigate-filter", "/api/v1/conductor/analytics/preview"}:
                for dependency in route.dependant.dependencies:
                    if dependency.name == "ctx":
                        self.app.dependency_overrides[dependency.call] = lambda: self.ctx
        async def session_override():
            async with self.sessions() as session:
                yield session
        self.app.dependency_overrides[get_session] = session_override
        self.client = AsyncClient(transport=ASGITransport(app=self.app), base_url="http://test")
        self.membership = patch.object(conductor_preview_routes, "resolve_environment_membership", new=AsyncMock(return_value=SimpleNamespace(allowed=True, role=UserRole.OWNER)))
        self.membership.start()

    async def asyncTearDown(self):
        self.membership.stop()
        await self.client.aclose()
        await self.engine.dispose()

    async def test_routes_are_mounted_and_request_schemas_apply(self):
        response = await self.client.post("/api/v1/conductor/investigate-filter", json={"environment_id": str(self.ids["env"]), "limit": 10})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["sample_count"], 2)
        bad = await self.client.post("/api/v1/conductor/investigate-filter", json={"environment_id": str(self.ids["env"]), "extra": True})
        self.assertEqual(bad.status_code, 422)
        chart = await self.client.post("/api/v1/conductor/analytics/preview", json={"spec": {"title": "Calls", "metric": "total_calls", "dimension": "day", "chart_type": "line"}})
        self.assertEqual(chart.status_code, 200, chart.text)
        self.assertFalse(chart.json()["persisted"])
        invalid = await self.client.post("/api/v1/conductor/analytics/preview", json={"spec": {"sql": "select * from calls"}})
        self.assertEqual(invalid.status_code, 400)
