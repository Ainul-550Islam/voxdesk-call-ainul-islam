"""HTTP preview with fake auth and fake snapshot storage, not an isolation test."""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import agent_version_routes as routes


def client_with_versions(monkeypatch, versions):
    app = FastAPI()
    app.include_router(routes.router)
    endpoint = next(r for r in routes.router.routes if r.path.endswith("/versions/merge"))
    ctx_dep = next(d.call for d in endpoint.dependant.dependencies if d.name == "ctx")
    app.dependency_overrides[ctx_dep] = lambda: SimpleNamespace(tenant="tenant-fixture")
    app.dependency_overrides[routes.get_db] = lambda: object()

    async def lookup(session, tenant, agent_id, number):
        assert tenant == "tenant-fixture" and agent_id == "agent-fixture"
        return versions.get(number)

    monkeypatch.setattr(routes.agent_service, "get_version_config_async", lookup)
    return TestClient(app)


def test_delete_resolution_and_unknown_path_reporting(monkeypatch):
    client = client_with_versions(monkeypatch, {1: {"a.b": 0}, 2: {}, 3: {"a.b": None}})
    response = client.post("/api/agents/agent-fixture/versions/merge", json={
        "base_version": 1, "ours_version": 2, "theirs_version": 3,
        "resolutions": {"a%2Eb": "ours", "unknown": "theirs"},
    })
    assert response.status_code == 200
    body = response.json()
    assert body["clean"] is True and body["merged"] == {}
    assert body["resolutions_applied"] == {"a%2Eb": "ours"}


def test_parent_replacement_conflict_is_returned(monkeypatch):
    client = client_with_versions(monkeypatch, {1: {"a": {"b": 0}}, 2: {"a": 3}, 3: {"a": {"b": 1}}})
    response = client.post("/api/agents/agent-fixture/versions/merge", json={
        "base_version": 1, "ours_version": 2, "theirs_version": 3,
    })
    assert response.status_code == 200
    body = response.json()
    assert not body["clean"] and body["merged"] == {"a": {"b": 0}}
    assert body["conflicts"][0]["path"] == "a"
    assert body["conflicts"][0]["ours_present"] is True


def test_bad_resolution_choice_is_http_422(monkeypatch):
    client = client_with_versions(monkeypatch, {})
    response = client.post("/api/agents/agent-fixture/versions/merge", json={
        "base_version": 1, "ours_version": 2, "theirs_version": 3, "resolutions": {"x": "delete"},
    })
    assert response.status_code == 422
