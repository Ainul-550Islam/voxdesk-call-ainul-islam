"""Minimal SQLite database and test-only dependency overrides for merge preview."""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest_asyncio
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api import agent_version_routes
from app.core.errors import AppError

TENANT = uuid.UUID("11111111-1111-4111-8111-111111111111")
OTHER_TENANT = uuid.UUID("22222222-2222-4222-8222-222222222222")
ENV = uuid.UUID("33333333-3333-4333-8333-333333333333")
OTHER_ENV = uuid.UUID("44444444-4444-4444-8444-444444444444")
AGENT = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
OTHER_AGENT = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
OURS = uuid.UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc")
THEIRS = uuid.UUID("dddddddd-dddd-4ddd-8ddd-dddddddddddd")
FOREIGN = uuid.UUID("eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee")
BASE = {"greeting": "hello", "flow": {"nodes": [{"id": "a"}], "mode": "rigid"}}
OURS_CONFIG = {"greeting": "ours", "flow": {"nodes": [{"id": "a"}], "mode": "flex"}}
THEIRS_CONFIG = {"greeting": "theirs", "flow": {"nodes": [{"id": "b"}], "mode": "rigid"}}


@pytest_asyncio.fixture(name="merge21_db")
async def db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for ddl in (
            "CREATE TABLE agents (id CHAR(32) PRIMARY KEY, tenant_id CHAR(32), environment_id CHAR(32), deleted_at DATETIME, archived_at DATETIME)",
            "CREATE TABLE agent_versions (tenant_id CHAR(32), agent_id CHAR(32), version_number INTEGER, config_snapshot JSON)",
            "CREATE TABLE agent_drafts (id CHAR(32) PRIMARY KEY, tenant_id CHAR(32), agent_id CHAR(32), config JSON)",
        ):
            await conn.execute(text(ddl))
        await conn.execute(text("INSERT INTO agents VALUES (:id,:t,:e,NULL,NULL)"),
                           [{"id": AGENT.hex, "t": TENANT.hex, "e": ENV.hex},
                            {"id": OTHER_AGENT.hex, "t": OTHER_TENANT.hex, "e": OTHER_ENV.hex}])
        await conn.execute(text("INSERT INTO agent_versions VALUES (:t,:a,1,:v)"),
                           [{"t": TENANT.hex, "a": AGENT.hex, "v": json.dumps(BASE)},
                            {"t": OTHER_TENANT.hex, "a": OTHER_AGENT.hex, "v": json.dumps(BASE)}])
        await conn.execute(text("INSERT INTO agent_drafts VALUES (:id,:t,:a,:v)"),
                           [{"id": OURS.hex, "t": TENANT.hex, "a": AGENT.hex, "v": json.dumps(OURS_CONFIG)},
                            {"id": THEIRS.hex, "t": TENANT.hex, "a": AGENT.hex, "v": json.dumps(THEIRS_CONFIG)},
                            {"id": FOREIGN.hex, "t": OTHER_TENANT.hex, "a": OTHER_AGENT.hex, "v": json.dumps(OURS_CONFIG)}])
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        yield session
    await engine.dispose()


def arguments(**kwargs):
    result = dict(tenant_id=TENANT, agent_id=AGENT, base_version=1,
                  ours_draft_id=OURS, theirs_draft_id=THEIRS, bound_environment_id=ENV)
    result.update(kwargs)
    return result


def app_for(session, *, tenant=TENANT, environment=ENV):
    app = FastAPI()
    app.include_router(agent_version_routes.router)
    route = next(r for r in agent_version_routes.router.routes if r.path.endswith("/drafts/merge-preview"))
    ctx_dependency = next(d.call for d in route.dependant.dependencies if d.name == "ctx")
    app.dependency_overrides[ctx_dependency] = lambda: SimpleNamespace(tenant_id=tenant, environment_id=environment)
    app.dependency_overrides[agent_version_routes.get_db] = lambda: session

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError):
        return JSONResponse(status_code=exc.status_code, content={"error": exc.code, "message": exc.message})
    return app


def http_client(app):
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def payload(**kwargs):
    result = {"base_version": 1, "ours_draft_id": str(OURS), "theirs_draft_id": str(THEIRS)}
    result.update(kwargs)
    return result
