"""PART-1 / P0 — a knowledge source that says ``pending`` must become ``synced``.

These tests drive the real worker (``app.knowledge.sync_jobs.sync_source``)
against the real ingestion pipeline (``create_document`` -> ``process_document``
-> chunks -> retrieval) with a scripted transport in place of the network. The
only fake is the HTTP fetcher; everything between the connector and the
embedding is production code, because the defect this phase fixes was invisible
precisely when tests stopped at "the connector returned an item".

Covered here:

* each of the four fetchable source types (url, gdrive, notion, onedrive)
  ingests text, marks the row ``synced`` and stores a cursor;
* a repeat pass with identical bytes re-uses the document instead of
  embedding it twice, and a provider removal *archives* rather than purges;
* the tenant boundary holds at the row level and at the credential level;
* the API refuses an unregistered ``source_type`` with 422, creates a manual
  source as ``synced`` (never ``pending``) and queues a durable job for the
  rest — which is what makes the status reachable at all.
"""
from __future__ import annotations

import json

from sqlalchemy import select

from app.db.enterprise_models import KnowledgeCollection, KnowledgeCollectionSource
from app.db.models import Connector, DurableJob, DocumentStatus, KnowledgeDocument
from app.jobs.types import JobType
from app.knowledge.connectors.base import HttpResponse
from app.knowledge.sync_jobs import load_credentials, sync_source
from tests.conftest import auth_headers


# --------------------------------------------------------------------------- #
# fakes
# --------------------------------------------------------------------------- #


class FakeFetcher:
    """A transport that answers from a routing table and records every call.

    Routed by substring so a test states the *documented* URL fragment it
    expects ("startPageToken", "files/abc/export") instead of rebuilding the
    query string — if the client changes the URL shape the test still fails at
    the right place, with the call log in the assertion message.
    """

    def __init__(self, routes: dict[str, object]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict[str, str]]] = []

    async def get(self, url: str, *, headers=None) -> HttpResponse:
        self.calls.append((url, dict(headers or {})))
        for fragment, answer in self.routes.items():
            if fragment in url:
                if callable(answer):
                    answer = answer(url)
                if isinstance(answer, HttpResponse):
                    return answer
                if isinstance(answer, bytes):
                    return HttpResponse(status=200, headers={}, content=answer)
                return HttpResponse(
                    status=200,
                    headers={"content-type": "application/json"},
                    content=json.dumps(answer).encode(),
                )
        raise AssertionError(f"unexpected request: {url}\ncalls so far: {self.calls}")

    def urls(self) -> list[str]:
        return [url for url, _headers in self.calls]


def _json(answer: dict) -> HttpResponse:
    return HttpResponse(
        status=200,
        headers={"content-type": "application/json"},
        content=json.dumps(answer).encode(),
    )


# --------------------------------------------------------------------------- #
# fixtures
# --------------------------------------------------------------------------- #


async def _collection(db, tenant, name: str = "Handbook") -> KnowledgeCollection:
    row = KnowledgeCollection(tenant_id=tenant.id, name=name)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _source(db, tenant, collection, *, source_type: str, source_id: str, uri: str = ""):
    row = KnowledgeCollectionSource(
        collection_id=collection.id,
        tenant_id=tenant.id,
        source_type=source_type,
        source_id=source_id,
        uri=uri,
        sync_status="pending",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _documents(db, tenant) -> list[KnowledgeDocument]:
    rows = await db.execute(
        select(KnowledgeDocument).where(KnowledgeDocument.tenant_id == tenant.id)
    )
    return list(rows.scalars().all())


# --------------------------------------------------------------------------- #
# url
# --------------------------------------------------------------------------- #


async def test_a_url_source_reaches_synced_and_its_text_is_stored(
    db, tenant_a, knowledge_storage
):
    collection = await _collection(db, tenant_a)
    source = await _source(
        db, tenant_a, collection,
        source_type="url", source_id="https://acme.example/policies/returns",
    )
    # A real page: HTML body, HTML content type. The pipeline refuses HTML, so
    # this is the exact shape that used to fail silently.
    fetcher = FakeFetcher({
        "/policies/returns": HttpResponse(
            status=200,
            headers={"content-type": "text/html; charset=utf-8"},
            content=(
                b"<html><body><h1>Returns</h1>"
                b"<p>Refunds are issued within 30 days.</p></body></html>"
            ),
        )
    })

    report = await sync_source(db, source, fetcher=fetcher)

    assert report.status == "synced"
    assert report.ingested == 1
    assert report.failed == 0
    await db.refresh(source)
    assert source.sync_status == "synced"
    assert source.error == ""
    assert source.documents_synced == 1
    assert source.last_sync_at is not None

    documents = await _documents(db, tenant_a)
    assert len(documents) == 1
    document = documents[0]
    assert document.status is DocumentStatus.READY
    assert document.doc_metadata["knowledge_source_id"] == str(source.id)
    assert document.doc_metadata["source_external_id"] == (
        "https://acme.example/policies/returns"
    )

    # The collection status is derived, not hand-set: one synced source means a
    # synced collection, which is what the UI shows.
    await db.refresh(collection)
    assert collection.sync_status == "synced"


async def test_a_source_with_no_credential_fails_permanently_not_silently(
    db, tenant_a, knowledge_storage, monkeypatch
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "gdrive_access_token", "", raising=False)
    collection = await _collection(db, tenant_a)
    source = await _source(
        db, tenant_a, collection, source_type="gdrive", source_id="folder-1"
    )

    report = await sync_source(db, source, fetcher=FakeFetcher({}))

    assert report.status == "failed"
    assert report.retryable is False
    await db.refresh(source)
    assert source.sync_status == "failed"
    assert "credential" in source.error or "access token" in source.error


# --------------------------------------------------------------------------- #
# gdrive
# --------------------------------------------------------------------------- #


async def test_gdrive_first_pass_stores_a_start_token_and_later_passes_use_delta(
    db, tenant_a, knowledge_storage, monkeypatch
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "gdrive_access_token", "drive-token", raising=False)
    collection = await _collection(db, tenant_a)
    source = await _source(
        db, tenant_a, collection, source_type="gdrive", source_id="folder-9"
    )

    first = FakeFetcher({
        "changes/startPageToken": {"startPageToken": "start-1"},
        "drive/v3/files?": {
            "files": [
                {
                    "id": "doc-1",
                    "name": "Refund policy",
                    "mimeType": "application/vnd.google-apps.document",
                    "modifiedTime": "2026-01-01T00:00:00Z",
                }
            ]
        },
        "/files/doc-1/export": b"Refunds take five business days.",
    })

    report = await sync_source(db, source, fetcher=first)

    assert report.status == "synced", report.error
    await db.refresh(source)
    assert source.sync_status == "synced"
    assert source.sync_cursor == "start-1"
    # A Google-native doc is exported, never downloaded with alt=media.
    assert any("/files/doc-1/export" in url for url in first.urls())
    assert not any("alt=media" in url for url in first.urls())
    export_calls = [h for url, h in first.calls if "/files/doc-1/export" in url]
    assert export_calls[0]["Authorization"] == "Bearer drive-token"

    documents = await _documents(db, tenant_a)
    assert [d.doc_metadata["drive_file_id"] for d in documents] == ["doc-1"]

    second = FakeFetcher({
        "changes?": {
            "changes": [
                {
                    "fileId": "doc-2",
                    "file": {
                        "id": "doc-2",
                        "name": "Shipping.txt",
                        "mimeType": "text/plain",
                    },
                }
            ],
            "newStartPageToken": "start-2",
        },
        "/files/doc-2": b"Shipping is free over 50 dollars.",
    })

    report = await sync_source(db, source, fetcher=second)

    assert report.status == "synced", report.error
    await db.refresh(source)
    assert source.sync_cursor == "start-2"
    # The delta pass asked for changes from the stored token, and did not list
    # the folder again (that would re-download every file).
    assert any("pageToken=start-1" in url for url in second.urls())
    assert not any("changes/startPageToken" in url for url in second.urls())
    assert source.documents_synced == 2


async def test_a_file_removed_at_the_provider_is_archived_not_purged(
    db, tenant_a, knowledge_storage, monkeypatch
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "gdrive_access_token", "drive-token", raising=False)
    collection = await _collection(db, tenant_a)
    source = await _source(
        db, tenant_a, collection, source_type="gdrive", source_id="folder-9"
    )
    source.sync_cursor = "start-1"
    await db.commit()

    # Present first, so there is a document to remove.
    present = FakeFetcher({
        "changes?": {
            "changes": [
                {"fileId": "doc-1", "file": {"id": "doc-1", "name": "a.txt", "mimeType": "text/plain"}}
            ],
            "newStartPageToken": "start-2",
        },
        "/files/doc-1": b"Alpha content that will be removed.",
    })
    assert (await sync_source(db, source, fetcher=present)).status == "synced"

    gone = FakeFetcher({
        "changes?": {
            "changes": [{"fileId": "doc-1", "removed": True}],
            "newStartPageToken": "start-3",
        }
    })
    report = await sync_source(db, source, fetcher=gone)

    assert report.archived == 1
    documents = await _documents(db, tenant_a)
    assert len(documents) == 1, "an archived document is kept, not deleted"
    assert documents[0].status is DocumentStatus.ARCHIVED
    assert documents[0].doc_metadata["drive_file_id"] == "doc-1"


async def test_the_same_bytes_twice_reuses_one_document(
    db, tenant_a, knowledge_storage
):
    collection = await _collection(db, tenant_a)
    source = await _source(
        db, tenant_a, collection,
        source_type="url", source_id="https://acme.example/faq.txt",
    )
    body = b"# FAQ\n\nWe answer the phone 24 hours a day."

    first = await sync_source(db, source, fetcher=FakeFetcher({"/faq.txt": body}))
    second = await sync_source(db, source, fetcher=FakeFetcher({"/faq.txt": body}))

    assert first.ingested == 1
    assert second.ingested == 0
    assert second.reused == 1
    assert len(await _documents(db, tenant_a)) == 1
    await db.refresh(source)
    # Cumulative "documents this source added", not "documents touched".
    assert source.documents_synced == 1


# --------------------------------------------------------------------------- #
# notion
# --------------------------------------------------------------------------- #


async def test_a_notion_page_becomes_a_markdown_document(
    db, tenant_a, knowledge_storage, monkeypatch
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "notion_access_token", "notion-token", raising=False)
    page_id = "1f2e3d4c5b6a7988786756453423120f"
    collection = await _collection(db, tenant_a)
    source = await _source(
        db, tenant_a, collection, source_type="notion", source_id=page_id
    )

    fetcher = FakeFetcher({
        f"/blocks/{page_id}/children": {
            "results": [
                {
                    "type": "heading_1",
                    "heading_1": {"rich_text": [{"plain_text": "Warranty"}]},
                },
                {
                    "type": "paragraph",
                    "paragraph": {
                        "rich_text": [{"plain_text": "Two years on all parts."}]
                    },
                },
            ],
            "has_more": False,
        },
        f"/pages/{page_id}": {"last_edited_time": "2026-02-02T10:00:00.000Z"},
    })

    report = await sync_source(db, source, fetcher=fetcher)

    assert report.status == "synced", report.error
    await db.refresh(source)
    assert source.sync_status == "synced"
    assert source.sync_cursor == "2026-02-02T10:00:00.000Z"
    documents = await _documents(db, tenant_a)
    assert len(documents) == 1
    assert documents[0].doc_metadata["notion_page_id"] == page_id
    # The header of the Notion API version is not optional.
    blocks_calls = [h for url, h in fetcher.calls if "/blocks/" in url]
    assert blocks_calls[0]["Notion-Version"] == "2022-06-28"
    assert blocks_calls[0]["Authorization"] == "Bearer notion-token"


# --------------------------------------------------------------------------- #
# onedrive
# --------------------------------------------------------------------------- #


async def test_onedrive_stores_the_delta_link_and_downloads_without_the_token(
    db, tenant_a, knowledge_storage, monkeypatch
):
    from app.core.config import settings

    monkeypatch.setattr(settings, "onedrive_access_token", "graph-token", raising=False)
    collection = await _collection(db, tenant_a)
    source = await _source(
        db, tenant_a, collection, source_type="onedrive", source_id="root"
    )

    fetcher = FakeFetcher({
        "/me/drive/root/delta": {
            "value": [
                {
                    "id": "item-1",
                    "name": "Price list.txt",
                    "file": {"mimeType": "text/plain"},
                    "lastModifiedDateTime": "2026-03-03T09:00:00Z",
                    "@microsoft.graph.downloadUrl": "https://storage.example/download/item-1",
                }
            ],
            "@odata.deltaLink": "https://graph.microsoft.com/v1.0/me/drive/root/delta?token=abc",
        },
        "storage.example/download/item-1": b"Prices start at 99 dollars.",
    })

    report = await sync_source(db, source, fetcher=fetcher)

    assert report.status == "synced", report.error
    await db.refresh(source)
    assert source.sync_cursor == (
        "https://graph.microsoft.com/v1.0/me/drive/root/delta?token=abc"
    )
    download_headers = [
        h for url, h in fetcher.calls if url.startswith("https://storage.example/")
    ]
    assert download_headers and download_headers[0] == {}, (
        "a pre-authenticated downloadUrl must not receive the Graph bearer token"
    )
    documents = await _documents(db, tenant_a)
    assert documents[0].doc_metadata["onedrive_item_id"] == "item-1"


# --------------------------------------------------------------------------- #
# tenant isolation
# --------------------------------------------------------------------------- #


async def test_a_credential_is_never_lent_across_tenants(db, tenant_a, tenant_b):
    shared_provider = "gdrive"
    ours = Connector(
        tenant_id=tenant_a.id,
        provider=shared_provider,
        status="connected",
        credential_ref="secret://memory/tenant-a",
        config={},
    )
    theirs = Connector(
        tenant_id=tenant_b.id,
        provider=shared_provider,
        status="connected",
        credential_ref="secret://memory/tenant-b",
        config={},
    )
    db.add_all([ours, theirs])
    await db.commit()

    from app.core.config import settings
    from app.security import secret_store

    store = secret_store.MemorySecretStore()
    refs = {
        "secret://memory/tenant-a": (str(tenant_a.id), f"connector:{shared_provider}", "token-a"),
    }
    # A MemorySecretStore only answers references it minted, so mint them.
    ref_a = store.put(str(tenant_a.id), f"connector:{shared_provider}", "token-a")
    ref_b = store.put(str(tenant_b.id), f"connector:{shared_provider}", "token-b")
    ours.credential_ref, theirs.credential_ref = ref_a, ref_b
    await db.commit()

    original = secret_store._default_store
    secret_store._default_store = store
    try:
        credentials = await load_credentials(
            db, tenant_id=tenant_a.id, source_type=shared_provider
        )
    finally:
        secret_store._default_store = original

    assert credentials["access_token"] == "token-a", refs
    assert credentials["access_token"] != "token-b"
    assert settings  # imported above only to prove the env path is reachable


# --------------------------------------------------------------------------- #
# API wiring
# --------------------------------------------------------------------------- #


async def test_creating_a_source_queues_a_durable_sync_job(
    client, db, owner_a, tenant_a, knowledge_storage
):
    collection = await _collection(db, tenant_a)
    headers = await auth_headers(client, owner_a)

    response = await client.post(
        f"/api/kb/collections/{collection.id}/sources",
        json={
            "source_type": "onedrive",
            "source_id": "root",
            "uri": "https://contoso.sharepoint.com/sites/kb",
        },
        headers=headers,
    )

    assert response.status_code in (200, 201), response.text
    body = response.json()
    assert body["sync_status"] == "pending"

    jobs = (await db.execute(select(DurableJob))).scalars().all()
    matching = [j for j in jobs if j.job_type == JobType.KNOWLEDGE_SOURCE_SYNC]
    assert len(matching) == 1, [j.job_type for j in jobs]
    assert matching[0].payload["source_id"] == body["id"]
    assert matching[0].tenant_id == tenant_a.id


async def test_a_manual_source_is_created_synced_and_queues_nothing(
    client, db, owner_a, tenant_a, knowledge_storage
):
    collection = await _collection(db, tenant_a)
    headers = await auth_headers(client, owner_a)

    response = await client.post(
        f"/api/kb/collections/{collection.id}/sources",
        json={"source_type": "s3", "source_id": "bucket/key.pdf", "uri": "s3://bucket/key.pdf"},
        headers=headers,
    )

    assert response.status_code in (200, 201), response.text
    assert response.json()["sync_status"] == "synced"
    jobs = (await db.execute(select(DurableJob))).scalars().all()
    assert [j for j in jobs if j.job_type == JobType.KNOWLEDGE_SOURCE_SYNC] == []


async def test_an_unregistered_source_type_is_refused_with_422(
    client, db, owner_a, tenant_a, knowledge_storage
):
    collection = await _collection(db, tenant_a)
    headers = await auth_headers(client, owner_a)

    response = await client.post(
        f"/api/kb/collections/{collection.id}/sources",
        json={"source_type": "dropbox", "source_id": "x"},
        headers=headers,
    )

    assert response.status_code == 422, response.text
    detail = response.text
    assert "source_type" in detail


async def test_a_connector_source_without_a_uri_is_refused(
    client, db, owner_a, tenant_a, knowledge_storage
):
    collection = await _collection(db, tenant_a)
    headers = await auth_headers(client, owner_a)

    response = await client.post(
        f"/api/kb/collections/{collection.id}/sources",
        json={"source_type": "gdrive", "source_id": "folder-1", "uri": ""},
        headers=headers,
    )

    assert response.status_code == 422, response.text
    assert "uri" in response.text


async def test_another_tenants_collection_is_a_404(
    client, db, owner_b, tenant_a, knowledge_storage
):
    collection = await _collection(db, tenant_a)
    headers = await auth_headers(client, owner_b)

    response = await client.post(
        f"/api/kb/collections/{collection.id}/sources",
        json={"source_type": "url", "source_id": "https://acme.example/x"},
        headers=headers,
    )

    assert response.status_code == 404, response.text


async def test_reindex_requeues_only_the_sources_that_can_be_re_read(
    client, db, owner_a, tenant_a, knowledge_storage
):
    collection = await _collection(db, tenant_a)
    manual = await _source(
        db, tenant_a, collection,
        source_type="document", source_id="uploaded.pdf", uri="s3://kb/uploaded.pdf",
    )
    manual.sync_status = "synced"
    fetchable = await _source(
        db, tenant_a, collection,
        source_type="url", source_id="https://acme.example/guide",
    )
    await db.commit()
    headers = await auth_headers(client, owner_a)

    response = await client.post(
        f"/api/kb/collections/{collection.id}/reindex", headers=headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sources_queued"] == 1
    assert body["manual_sources"] == 1

    await db.refresh(manual)
    await db.refresh(fetchable)
    assert manual.sync_status == "synced", "a manual source cannot be re-fetched"
    assert fetchable.sync_status == "pending"

    keys = [
        j.idempotency_key
        for j in (await db.execute(select(DurableJob))).scalars().all()
        if j.job_type == JobType.KNOWLEDGE_SOURCE_SYNC
    ]
    assert keys == [f"knowledge.source_sync:{fetchable.id}:force"]


async def test_sync_status_reports_the_new_columns(
    client, db, owner_a, tenant_a, knowledge_storage
):
    collection = await _collection(db, tenant_a)
    source = await _source(
        db, tenant_a, collection,
        source_type="notion", source_id="a" * 32,
    )
    source.documents_synced = 4
    source.sync_cursor = "2026-05-05T00:00:00.000Z"
    await db.commit()
    headers = await auth_headers(client, owner_a)

    response = await client.get(
        f"/api/kb/collections/{collection.id}/sync-status", headers=headers
    )

    assert response.status_code == 200, response.text
    listed = response.json()["sources"][0]
    assert listed["documents_synced"] == 4
    assert listed["sync_cursor_set"] is True
    assert listed["id"] == str(source.id)


# --------------------------------------------------------------------------- #
# reachability: the durable job can actually run this code
# --------------------------------------------------------------------------- #


def test_the_sync_job_type_is_registered_with_the_job_registry():
    """A job type nobody handles is a queue that never moves.

    ``app/jobs/registry.py`` is the only place handlers are wired; if this
    import is missing, ``enqueue`` accepts the job and no worker can ever run
    it — the exact failure mode the API used to have with ``pending`` rows.
    """
    from app.jobs import registry as job_registry
    from app.jobs.types import JobType, handler_for

    job_registry.bootstrap()
    handler = handler_for(JobType.KNOWLEDGE_SOURCE_SYNC)
    assert handler is not None
    assert handler.__module__ == "app.knowledge.sync_jobs"


async def test_the_durable_handler_syncs_a_source_end_to_end(
    tenant_a, knowledge_storage, monkeypatch, concurrent_sessionmaker
):
    """Run the real handler: its own session, tenant context, the same worker.

    `concurrent_sessionmaker` (a file-backed database) is required, not a
    convenience: the default in-memory fixture hands every session one shared
    SQLite connection, so a handler that opens its own session would block on
    the test's open session forever. That is an artifact of SQLite; PostgreSQL
    gives each session its own connection, which is what this fixture mimics.
    """
    from app.db.enterprise_models import KnowledgeCollection, KnowledgeCollectionSource
    from app.jobs.types import ExecutionResult
    from app.knowledge import sync_jobs

    async with concurrent_sessionmaker() as setup:
        collection = KnowledgeCollection(tenant_id=tenant_a.id, name="Hours")
        setup.add(collection)
        await setup.flush()
        source = KnowledgeCollectionSource(
            collection_id=collection.id,
            tenant_id=tenant_a.id,
            source_type="url",
            source_id="https://acme.example/opening-hours",
            uri="",
            sync_status="pending",
        )
        setup.add(source)
        await setup.commit()
        source_id = source.id

    monkeypatch.setattr(sync_jobs, "get_sessionmaker", lambda: concurrent_sessionmaker)
    original = sync_jobs.get_connector

    def connector_with_fake_transport(context):
        return original(
            type(context)(
                tenant_id=context.tenant_id,
                source_type=context.source_type,
                source_id=context.source_id,
                uri=context.uri,
                credentials=context.credentials,
                config=context.config,
                fetcher=FakeFetcher({"opening-hours": b"<p>We open at nine.</p>"}),
                max_items=context.max_items,
            )
        )

    monkeypatch.setattr(sync_jobs, "get_connector", connector_with_fake_transport)

    class Job:
        tenant_id = tenant_a.id
        payload = {"source_id": str(source_id)}

    result = await sync_jobs.handle_knowledge_source_sync(Job())

    assert isinstance(result, ExecutionResult)
    assert result.success is True
    async with concurrent_sessionmaker() as check:
        row = await check.get(KnowledgeCollectionSource, source_id)
        assert row.sync_status == "synced"
        assert row.documents_synced == 1
