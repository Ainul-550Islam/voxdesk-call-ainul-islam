"""P13 accuracy: tenant vocabulary service and API, against the test database.

Covers validation, the per-tenant limit, CSV import, tenant isolation, the audit
row written for every change, and the RBAC rules on the routes.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.agent.providers.boost_support import KEYWORD_BOOST_PROVIDERS
from app.db.models import AuditLog
from app.services import vocabulary_service as svc
from app.services.vocabulary_service import VocabularyError
from tests.conftest import auth_headers  # noqa: F401  (fixture helper used via client)


async def _terms(db, tenant_id):
    return [t.term for t in await svc.list_terms(db, tenant_id)]


@pytest.mark.asyncio
async def test_add_term_stores_normalised_form_and_defaults(db, tenant_a, owner_a):
    row = await svc.add_term(db, tenant_id=tenant_a.id, term="  Zenith   Plus ", actor_user_id=owner_a.id)
    assert row.term == "Zenith Plus"
    assert row.normalized_term == "zenith plus"
    assert row.kind == "other"
    assert row.boost == svc.DEFAULT_BOOST


@pytest.mark.asyncio
async def test_same_name_in_different_case_is_a_duplicate(db, tenant_a):
    await svc.add_term(db, tenant_id=tenant_a.id, term="Dr. Rahim", kind="person")
    with pytest.raises(VocabularyError, match="already"):
        await svc.add_term(db, tenant_id=tenant_a.id, term="dr. rahim")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "term,kind,boost,message",
    [
        ("", "other", None, "empty"),
        ("x" * 65, "other", None, "longer"),
        ("bad<script>", "other", None, "not allowed"),
        ("ok", "vendor", None, "kind must"),
        ("ok", "product", 0.5, "boost must"),
        ("ok", "product", 11, "boost must"),
    ],
)
async def test_invalid_inputs_are_refused(db, tenant_a, term, kind, boost, message):
    with pytest.raises(VocabularyError, match=message):
        await svc.add_term(db, tenant_id=tenant_a.id, term=term, kind=kind, boost=boost)


@pytest.mark.asyncio
async def test_bangla_names_are_accepted(db, tenant_a):
    row = await svc.add_term(db, tenant_id=tenant_a.id, term="শেখ রহিম", kind="person")
    assert row.term == "শেখ রহিম"


@pytest.mark.asyncio
async def test_tenant_limit_is_enforced(db, tenant_a):
    for i in range(svc.MAX_TERMS_PER_TENANT):
        await svc.add_term(db, tenant_id=tenant_a.id, term=f"term {i}", commit=False)
    await db.commit()
    with pytest.raises(VocabularyError, match="at most"):
        await svc.add_term(db, tenant_id=tenant_a.id, term="one too many")


@pytest.mark.asyncio
async def test_csv_import_skips_duplicates_reports_bad_rows_and_keeps_good_ones(db, tenant_a):
    await svc.add_term(db, tenant_id=tenant_a.id, term="Zenith Plus")
    csv_text = (
        "term,kind,boost\n"
        "Zenith Plus,product,3\n"      # duplicate -> skipped
        "Dr. Rahim,person,2.5\n"       # good
        "Bad<tag>,other,\n"            # bad -> reported
        "Clinic Lite,product,abc\n"    # bad boost -> reported
        "Sun Care,product,\n"          # good, default boost
    )
    result = await svc.import_csv(db, tenant_id=tenant_a.id, text=csv_text)
    assert result.added == ["Dr. Rahim", "Sun Care"]
    assert result.skipped == ["Zenith Plus"]
    assert len(result.errors) == 2
    assert await _terms(db, tenant_a.id) == ["Dr. Rahim", "Sun Care", "Zenith Plus"]


@pytest.mark.asyncio
async def test_csv_import_over_the_limit_is_refused_whole(db, tenant_a):
    for i in range(svc.MAX_TERMS_PER_TENANT - 1):
        await svc.add_term(db, tenant_id=tenant_a.id, term=f"seed {i}", commit=False)
    await db.commit()
    with pytest.raises(VocabularyError, match="exceed"):
        await svc.import_csv(db, tenant_id=tenant_a.id, text="a\nb\n")
    assert len(await svc.list_terms(db, tenant_a.id)) == svc.MAX_TERMS_PER_TENANT - 1


@pytest.mark.asyncio
async def test_boost_terms_are_tenant_isolated(db, tenant_a, tenant_b):
    await svc.add_term(db, tenant_id=tenant_a.id, term="Alpha Care", boost=4.0)
    await svc.add_term(db, tenant_id=tenant_b.id, term="Beta Care")
    boosted_a = await svc.boost_terms_for_tenant(db, tenant_a.id)
    assert boosted_a == [("Alpha Care", 4.0)]


@pytest.mark.asyncio
async def test_every_change_writes_an_audit_row(db, tenant_a, owner_a):
    row = await svc.add_term(db, tenant_id=tenant_a.id, term="Audit Me", actor_user_id=owner_a.id)
    await svc.remove_term(db, tenant_id=tenant_a.id, term_id=row.id, actor_user_id=owner_a.id)
    events = (
        await db.execute(
            select(AuditLog.event_type).where(AuditLog.tenant_id == tenant_a.id)
        )
    ).scalars().all()
    assert "vocabulary.term_added" in events
    assert "vocabulary.term_removed" in events


@pytest.mark.asyncio
async def test_remove_only_touches_own_tenant(db, tenant_a, tenant_b):
    row = await svc.add_term(db, tenant_id=tenant_b.id, term="Other Tenant")
    assert await svc.remove_term(db, tenant_id=tenant_a.id, term_id=row.id) is False
    assert await _terms(db, tenant_b.id) == ["Other Tenant"]


def test_boost_capable_providers_match_the_stt_adapters():
    # Every provider in this set is one whose adapter receives the keyword list.
    assert {"deepgram", "assemblyai", "openai_whisper", "azure", "google", "soniox"} == set(
        KEYWORD_BOOST_PROVIDERS
    )


# ------------------------------------------------------------------- API ---

@pytest.mark.asyncio
async def test_api_owner_can_add_list_import_and_delete(client, owner_a, tenant_a, db):
    headers = await auth_headers(client, owner_a)
    created = await client.post(
        "/api/vocabulary/terms", json={"term": "Zenith Plus", "kind": "product", "boost": 3}, headers=headers
    )
    assert created.status_code == 201, created.text
    term_id = created.json()["id"]

    listed = await client.get("/api/vocabulary/terms", headers=headers)
    assert [t["term"] for t in listed.json()] == ["Zenith Plus"]

    imported = await client.post(
        "/api/vocabulary/terms/import",
        json={"csv": "term,kind\nDr. Rahim,person\n"},
        headers=headers,
    )
    assert imported.status_code == 200
    assert imported.json()["added"] == ["Dr. Rahim"]

    deleted = await client.delete(f"/api/vocabulary/terms/{term_id}", headers=headers)
    assert deleted.status_code == 204
    missing = await client.delete(f"/api/vocabulary/terms/{uuid.uuid4()}", headers=headers)
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_api_invalid_term_returns_422(client, owner_a):
    headers = await auth_headers(client, owner_a)
    resp = await client.post("/api/vocabulary/terms", json={"term": "bad<x>"}, headers=headers)
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_api_agent_role_can_read_but_not_write(client, agent_a):
    headers = await auth_headers(client, agent_a)
    read = await client.get("/api/vocabulary/terms", headers=headers)
    write = await client.post("/api/vocabulary/terms", json={"term": "Nope"}, headers=headers)
    assert read.status_code == 200  # the agent role has KNOWLEDGE_READ through the viewer set
    assert write.status_code == 403  # ...but not KNOWLEDGE_WRITE


@pytest.mark.asyncio
async def test_api_requires_authentication(client):
    resp = await client.get("/api/vocabulary/terms")
    assert resp.status_code in (401, 403)
