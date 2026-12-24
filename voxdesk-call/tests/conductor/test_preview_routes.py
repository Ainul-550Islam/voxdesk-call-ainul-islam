"""Direct route-function tests; FastAPI dependency auth is not exercised here."""
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from sqlalchemy import insert
from app.api import conductor_preview_routes as routes
from app.auth.dependencies import TenantContext
from app.auth.permissions import Permission
from app.db.models import Environment, UserRole
from tests.conductor.conductor_preview_fixture import fixture


class PreviewRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine, self.sessions, self.ids = await fixture()
        self.ctx = TenantContext(user=SimpleNamespace(id=uuid.uuid4(), role=UserRole.OWNER),
                                 tenant=SimpleNamespace(id=self.ids["tenant"], organization_id=None))
        async with self.engine.begin() as conn:
            await conn.run_sync(Environment.__table__.create)
            await conn.execute(insert(Environment.__table__), dict(
                id=self.ids["env"], tenant_id=self.ids["tenant"], name="production", slug="production",
                kind="production", status="active",
            ))

    async def asyncTearDown(self):
        await self.engine.dispose()

    async def test_investigation_returns_scoped_rows_with_mocked_membership(self):
        i = self.ids
        access = SimpleNamespace(allowed=True, role=UserRole.OWNER)
        async with self.sessions() as session:
            with patch.object(routes, "resolve_environment_membership", new=AsyncMock(return_value=access)):
                result = await routes.investigate_filter_preview(routes.InvestigationFilterBody(environment_id=i["env"]), ctx=self.ctx, session=session)
        self.assertEqual(result["sample_count"], 2)
        self.assertFalse(result["model_input_contains_call_ids"])

    async def test_environment_binding_membership_and_call_read_all_guard(self):
        i = self.ids
        async with self.sessions() as session:
            bound = TenantContext(user=self.ctx.user, tenant=self.ctx.tenant, environment_id=uuid.uuid4())
            with self.assertRaises(HTTPException) as exc:
                await routes.investigate_filter_preview(routes.InvestigationFilterBody(environment_id=i["env"]), ctx=bound, session=session)
            self.assertEqual(exc.exception.status_code, 403)
            for access in (SimpleNamespace(allowed=False, role=None), SimpleNamespace(allowed=True, role=UserRole.AGENT)):
                with patch.object(routes, "resolve_environment_membership", new=AsyncMock(return_value=access)):
                    with self.assertRaises(HTTPException) as exc:
                        await routes.investigate_filter_preview(routes.InvestigationFilterBody(environment_id=i["env"]), ctx=self.ctx, session=session)
                    self.assertEqual(exc.exception.status_code, 403)
            custom = TenantContext(user=self.ctx.user, tenant=self.ctx.tenant, custom_permissions=frozenset({Permission.CALL_READ_ALL}))
            with patch.object(routes, "resolve_environment_membership", new=AsyncMock(return_value=SimpleNamespace(allowed=True, role=UserRole.AGENT))):
                with self.assertRaises(HTTPException) as exc:
                    await routes.investigate_filter_preview(routes.InvestigationFilterBody(environment_id=i["env"]), ctx=custom, session=session)
                self.assertEqual(exc.exception.status_code, 403)
            restricted = TenantContext(user=self.ctx.user, tenant=self.ctx.tenant, scopes=frozenset({Permission.CALL_READ_ALL.value}))
            with patch.object(routes, "resolve_environment_membership", new=AsyncMock(return_value=SimpleNamespace(allowed=True, role=UserRole.OWNER))):
                with self.assertRaises(HTTPException) as exc:
                    await routes.investigate_filter_preview(routes.InvestigationFilterBody(environment_id=i["env"]), ctx=restricted, session=session)
                self.assertEqual(exc.exception.status_code, 403)

    async def test_chart_preview_never_writes_and_bad_spec_returns_400(self):
        valid = {"title": "Calls", "metric": "total_calls", "dimension": "day", "chart_type": "line"}
        result = await routes.analytics_chart_preview(routes.ChartPreviewBody(spec=valid), ctx=self.ctx)
        self.assertFalse(result["persisted"])
        with self.assertRaises(HTTPException) as exc:
            await routes.analytics_chart_preview(routes.ChartPreviewBody(spec={**valid, "sql": "select"}), ctx=self.ctx)
        self.assertEqual(exc.exception.status_code, 400)
