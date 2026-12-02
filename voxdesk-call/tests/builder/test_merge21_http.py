import pytest
from sqlalchemy import text
from tests.builder.merge21_support import (AGENT, OTHER_ENV, OTHER_TENANT, OURS, arguments, app_for, db as _db_fixture, http_client, payload)  # noqa: F401


@pytest.mark.asyncio
async def test_http_preview_then_resolution_with_real_sql_queries(merge21_db):
    async with http_client(app_for(merge21_db)) as client:
        url = f"/api/agents/{AGENT}/drafts/merge-preview"
        r = await client.post(url, json=payload())
        assert r.status_code == 200 and not r.json()["clean"]
        result = r.json()
        r = await client.post(url, json=payload(resolutions={"greeting": "ours"}, expected_preview_token=result["preview_token"]))
        assert r.status_code == 200 and r.json()["clean"] and r.json()["persisted"] is False


@pytest.mark.asyncio
async def test_http_404_for_foreign_tenant_and_environment(merge21_db):
    url = f"/api/agents/{AGENT}/drafts/merge-preview"
    for app in (app_for(merge21_db, tenant=OTHER_TENANT), app_for(merge21_db, environment=OTHER_ENV)):
        async with http_client(app) as client:
            response = await client.post(url, json=payload())
            assert response.status_code == 404
            assert "merged" not in response.json()


@pytest.mark.asyncio
async def test_http_stale_conflict_and_validation(merge21_db):
    url = f"/api/agents/{AGENT}/drafts/merge-preview"
    async with http_client(app_for(merge21_db)) as client:
        first = (await client.post(url, json=payload())).json()
        await merge21_db.execute(text("UPDATE agent_drafts SET config='{}' WHERE id=:id"), {"id": OURS.hex})
        stale = await client.post(url, json=payload(resolutions={"greeting": "ours"}, expected_preview_token=first["preview_token"]))
        assert stale.status_code == 409
        invalid = await client.post(url, json=payload(base_version=True))
        assert invalid.status_code == 422


@pytest.mark.asyncio
async def test_missing_token_is_400_and_unknown_choice_is_422(merge21_db):
    url = f"/api/agents/{AGENT}/drafts/merge-preview"
    async with http_client(app_for(merge21_db)) as client:
        missing = await client.post(url, json=payload(resolutions={"greeting": "ours"}))
        assert missing.status_code == 400
        invalid = await client.post(url, json=payload(resolutions={"greeting": "delete"}))
        assert invalid.status_code == 422
