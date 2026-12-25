"""A database that refuses the connection answers 503, never a bare 500."""

from __future__ import annotations

import pytest
from asyncpg import exceptions as pg_errors
from httpx import ASGITransport, AsyncClient

from app.db.session import get_session
from app.main import app


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        pg_errors.InvalidPasswordError,
        pg_errors.InvalidCatalogNameError,
        pg_errors.CannotConnectNowError,
        pg_errors.TooManyConnectionsError,
    ],
)
async def test_login_refusal_is_a_coded_503(error):
    async def _refused():
        raise error("refused")
        yield  # pragma: no cover

    app.dependency_overrides[get_session] = _refused
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            response = await client.get("/api/v1/public/site/manifest")
    finally:
        app.dependency_overrides.pop(get_session, None)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
