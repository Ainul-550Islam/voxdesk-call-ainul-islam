"""The worker that makes ``sync_status`` move.

Before this module, ``POST /api/kb/collections/{id}/sources`` wrote a row with
``sync_status="pending"`` and nothing on the platform ever touched it again:
URL, Drive, Notion, OneDrive, ``api``, ``connector`` and ``s3`` sources all sat
``pending`` forever. This is the missing consumer, registered as the durable job
``knowledge.source_sync``.

Shape of one pass (:func:`sync_source`):

    load source (tenant-scoped) -> resolve credentials -> connector
      -> list_changes(cursor) -> [create_document -> process_document] per item
      -> archive documents the provider says are gone
      -> persist cursor + counters + status

Invariants, each of which is a test:

* **Tenant-scoped.** The source is loaded by ``id`` *and* ``tenant_id``, the
  connector is built from that row only, and every document write goes through
  ``create_document`` which stamps the same tenant. A source id from another
  tenant is simply not found.
* **Idempotent.** Content is deduplicated by hash inside ``create_document``, so
  re-running the job for the same source re-uses the existing document instead
  of embedding it twice. The cursor is only advanced when the pass succeeded.
* **Bounded.** One pass ingests at most ``ConnectorContext.max_items``
  documents; the cursor makes the next pass continue.
* **Failure is a state.** ``sync_status`` becomes ``failed`` with a safe
  message on the row, and the job reports transient vs permanent so the worker
  can retry a timeout without retrying a bad credential forever.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import log
from app.db.enterprise_models import KnowledgeCollection, KnowledgeCollectionSource
from app.db.models import AuditAction, Connector, DocumentStatus, KnowledgeDocument
from app.db.rls import set_tenant_context
from app.db.session import get_sessionmaker
from app.jobs.models import PermanentJobError, RetryableJobError
from app.jobs.types import ExecutionResult, JobType, register_handler
from app.knowledge.connectors import (
    ConnectorContext,
    ConnectorError,
    UnknownSourceType,
    get_connector,
    is_manual_source_type,
)
from app.knowledge.ingest import (
    DuplicateDocument,
    ValidationError,
    archive_document,
    create_document,
    process_document,
)
from app.security.secret_store import SecretStoreError, get_secret_store

#: ``source_type`` -> the ``connectors.provider`` rows that may hold its
#: credential. One mapping so the job never invents a provider name.
CREDENTIAL_PROVIDERS: dict[str, tuple[str, ...]] = {
    "gdrive": ("gdrive", "google_drive"),
    "notion": ("notion",),
    "onedrive": ("onedrive", "sharepoint"),
}

#: Deployment-level tokens, for a single-tenant install that has not connected
#: the provider through OAuth. Read from settings only — never from a row.
ENV_TOKEN_SETTINGS: dict[str, str] = {
    "gdrive": "gdrive_access_token",
    "notion": "notion_access_token",
    "onedrive": "onedrive_access_token",
}

#: Upper bound on the document scan used to apply provider deletions. The
#: metadata column is JSON, which SQLite and PostgreSQL index differently, so
#: the match is done in Python over a bounded window rather than with a
#: dialect-specific JSON predicate.
_REMOVAL_SCAN_LIMIT = 2000


@dataclass
class SyncReport:
    """What one pass actually did. Returned by the job and asserted by tests."""

    source_id: str
    source_type: str
    status: str
    ingested: int = 0
    reused: int = 0
    failed: int = 0
    archived: int = 0
    skipped: int = 0
    cursor: str | None = None
    error: str = ""
    retryable: bool = False
    document_ids: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "synced"


# --------------------------------------------------------------------------- #
# credentials
# --------------------------------------------------------------------------- #


async def load_credentials(
    session: AsyncSession, *, tenant_id: uuid.UUID, source_type: str
) -> dict:
    """The tenant's credential for this provider, or ``{}``.

    Two documented sources only: the encrypted secret store behind a
    ``connectors`` row, and the deployment's environment. A credential never
    comes from the request, from the source row's ``uri``, or from a job
    payload (the payload is scanned for credential-shaped keys at enqueue).
    """
    from app.core.config import settings

    providers = CREDENTIAL_PROVIDERS.get(source_type, ())
    for provider in providers:
        row = (
            await session.execute(
                select(Connector).where(
                    Connector.tenant_id == tenant_id,
                    Connector.provider == provider,
                    Connector.status != "disconnected",
                )
            )
        ).scalars().first()
        if row is None or not row.credential_ref:
            continue
        try:
            raw = get_secret_store().get(
                str(tenant_id), f"connector:{provider}", row.credential_ref
            )
        except SecretStoreError as exc:
            raise ConnectorError(
                "the stored credential for this source is unavailable"
            ) from exc
        credentials: dict = {"access_token": raw}
        import json

        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            credentials = parsed
            credentials.setdefault("access_token", parsed.get("token") or "")
        credentials.update({k: v for k, v in (row.config or {}).items() if k == "drive_id"})
        if credentials.get("access_token"):
            return credentials

    env_attr = ENV_TOKEN_SETTINGS.get(source_type)
    if env_attr:
        token = str(getattr(settings, env_attr, "") or "").strip()
        if token:
            return {"access_token": token, "source": "environment"}
    return {}


# --------------------------------------------------------------------------- #
# one pass
# --------------------------------------------------------------------------- #


def _source_metadata(source: KnowledgeCollectionSource, item_external_id: str) -> dict:
    metadata = {
        "knowledge_source_id": str(source.id),
        "knowledge_source_type": source.source_type,
        "source_external_id": item_external_id,
    }
    return metadata


async def _archive_removed(
    session: AsyncSession, *, tenant_id: uuid.UUID, source: KnowledgeCollectionSource, removed
) -> int:
    """Archive documents for provider items that no longer exist.

    Archived, not purged: an operator must be able to see what a bad delta
    would have deleted before it is gone, and retrieval stops immediately
    because ``ARCHIVED`` is not a searchable status.
    """
    if not removed:
        return 0
    missing = {str(value) for value in removed if value}
    if not missing:
        return 0
    rows = (
        await session.execute(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.tenant_id == tenant_id,
                KnowledgeDocument.status != DocumentStatus.ARCHIVED,
                cast(KnowledgeDocument.doc_metadata, String).like(f"%{source.id}%"),
            )
            .limit(_REMOVAL_SCAN_LIMIT)
        )
    ).scalars().all()

    archived = 0
    for document in rows:
        metadata = document.doc_metadata or {}
        if str(metadata.get("knowledge_source_id")) != str(source.id):
            continue
        if str(metadata.get("source_external_id")) not in missing:
            continue
        await archive_document(session, document)
        archived += 1
    return archived


async def _ingest_item(session: AsyncSession, *, tenant_id: uuid.UUID, source, item, data: bytes):
    """Create + process one document. Returns ``(document, reused)``."""
    metadata = {**_source_metadata(source, item.external_id), **dict(item.metadata or {})}
    try:
        result = await create_document(
            session,
            tenant_id=tenant_id,
            data=data,
            filename=item.filename,
            title=item.title,
            declared_mime=item.mime,
            metadata=metadata,
        )
    except DuplicateDocument as duplicate:
        document = duplicate.document
        # Same bytes as an existing document in this tenant. Re-processing is
        # only needed when the earlier attempt did not finish.
        if document.status in (DocumentStatus.UPLOADED, DocumentStatus.FAILED):
            await process_document(session, document)
        return document, True

    await process_document(session, result.document)
    return result.document, False


async def sync_source(
    session: AsyncSession,
    source: KnowledgeCollectionSource,
    *,
    fetcher=None,
    force: bool = False,
    now: datetime | None = None,
) -> SyncReport:
    """Run one sync pass for one source row. Never raises for a bad source.

    ``fetcher`` is the test seam: production passes ``None`` and the connector
    builds the SSRF-guarded ``HttpxFetcher``. A test passes a scripted fake and
    exercises the whole path — status transitions, cursor, document creation,
    chunking and retrieval — without a network.
    """
    moment = now or datetime.now(timezone.utc)
    report = SyncReport(
        source_id=str(source.id), source_type=source.source_type, status=source.sync_status
    )

    if is_manual_source_type(source.source_type):
        # Nothing to fetch: the operator supplied the content. Marking it
        # synced is a fact, not a promise.
        source.sync_status = "synced"
        source.last_sync_at = moment
        source.error = ""
        await session.commit()
        report.status = "synced"
        return report

    try:
        credentials = await load_credentials(
            session, tenant_id=source.tenant_id, source_type=source.source_type
        )
    except ConnectorError as exc:
        return await _fail(session, source, report, str(exc), moment)

    context = ConnectorContext(
        tenant_id=source.tenant_id,
        source_type=source.source_type,
        source_id=source.source_id,
        uri=source.uri,
        credentials=credentials,
        config={},
        fetcher=fetcher,
    )

    try:
        connector = get_connector(context)
    except UnknownSourceType:
        return await _fail(
            session,
            source,
            report,
            f"no connector is registered for source type {source.source_type!r}",
            moment,
        )

    source.sync_status = "syncing"
    source.error = ""
    await session.commit()

    cursor = None if force else getattr(source, "sync_cursor", None)
    try:
        changes = await connector.list_changes(cursor)
    except ConnectorError as exc:
        return await _fail(session, source, report, str(exc), moment, retryable=exc.retryable)

    for item in changes.items:
        try:
            data = item.data if item.data is not None else await connector.fetch(item)
        except ConnectorError as exc:
            # One unreadable file must not abandon the rest of the pass.
            report.failed += 1
            log.warning(
                "knowledge.sync_item_failed",
                source_id=str(source.id),
                external_id=item.external_id[:120],
                error=str(exc)[:200],
            )
            continue
        if not data:
            report.skipped += 1
            continue
        try:
            document, reused = await _ingest_item(
                session, tenant_id=source.tenant_id, source=source, item=item, data=data
            )
        except ValidationError as exc:
            report.skipped += 1
            log.info(
                "knowledge.sync_item_rejected",
                source_id=str(source.id),
                external_id=item.external_id[:120],
                reason=str(exc)[:200],
            )
            continue
        if reused:
            report.reused += 1
        else:
            report.ingested += 1
        report.document_ids.append(str(document.id))
        if document.status is DocumentStatus.FAILED:
            report.failed += 1

    report.archived = await _archive_removed(
        session, tenant_id=source.tenant_id, source=source, removed=changes.removed
    )

    source.sync_status = "synced"
    source.last_sync_at = moment
    source.error = (
        f"{report.failed} item(s) could not be read" if report.failed else ""
    )
    if changes.next_cursor:
        source.sync_cursor = changes.next_cursor
    source.documents_synced = int(getattr(source, "documents_synced", 0) or 0) + report.ingested
    report.status = "synced"
    report.cursor = changes.next_cursor

    await _refresh_collection_status(session, source)
    await session.commit()
    await _audit(session, source, report, moment)

    log.info(
        "knowledge.source_synced",
        tenant_id=str(source.tenant_id),
        source_id=str(source.id),
        source_type=source.source_type,
        ingested=report.ingested,
        reused=report.reused,
        failed=report.failed,
        archived=report.archived,
    )
    return report


async def _refresh_collection_status(
    session: AsyncSession, source: KnowledgeCollectionSource
) -> None:
    """Collection status is derived from its sources, never set by hand."""
    collection = await session.get(KnowledgeCollection, source.collection_id)
    if collection is None:
        return
    statuses = (
        await session.execute(
            select(KnowledgeCollectionSource.sync_status).where(
                KnowledgeCollectionSource.collection_id == source.collection_id
            )
        )
    ).scalars().all()
    if any(status == "failed" for status in statuses):
        collection.sync_status = "failed"
    elif any(status in {"pending", "syncing"} for status in statuses):
        collection.sync_status = "syncing"
    else:
        collection.sync_status = "synced"
        collection.last_sync_at = datetime.now(timezone.utc)
    collection.updated_at = datetime.now(timezone.utc)


async def _fail(
    session: AsyncSession,
    source: KnowledgeCollectionSource,
    report: SyncReport,
    message: str,
    moment: datetime,
    *,
    retryable: bool = False,
) -> SyncReport:
    source.sync_status = "failed"
    source.error = message[:500]
    source.last_sync_at = moment
    report.status = "failed"
    report.error = message[:500]
    report.retryable = retryable
    await _refresh_collection_status(session, source)
    await session.commit()
    log.warning(
        "knowledge.source_sync_failed",
        source_id=str(source.id),
        source_type=source.source_type,
        reason=message[:200],
        retryable=retryable,
    )
    return report


async def _audit(
    session: AsyncSession,
    source: KnowledgeCollectionSource,
    report: SyncReport,
    moment: datetime,
) -> None:
    """One audit line per successful pass: who/what wrote these documents."""
    from app.auth.identity.events import emit

    await emit(
        session,
        AuditAction.KNOWLEDGE_SOURCE_SYNCED,
        tenant_id=source.tenant_id,
        detail={
            "source_id": str(source.id),
            "source_type": source.source_type,
            "ingested": report.ingested,
            "reused": report.reused,
            "failed": report.failed,
            "archived": report.archived,
            "synced_at": moment.isoformat(),
        },
    )


# --------------------------------------------------------------------------- #
# job handler
# --------------------------------------------------------------------------- #


@register_handler(JobType.KNOWLEDGE_SOURCE_SYNC)
async def handle_knowledge_source_sync(job) -> ExecutionResult:
    """Durable handler: one source, one tenant, one session of its own."""
    payload = job.payload or {}
    raw = payload.get("source_id")
    if not isinstance(raw, str):
        raise PermanentJobError(
            "knowledge_source_payload", "the job payload has no source_id"
        )
    try:
        source_id = uuid.UUID(raw)
    except ValueError as exc:
        raise PermanentJobError(
            "knowledge_source_payload", "the job payload source_id is not a UUID"
        ) from exc

    async with get_sessionmaker()() as session:
        # RLS is enabled on the knowledge tables: the job process has no
        # request to install tenant context, so it installs it explicitly
        # before reading anything.
        await set_tenant_context(session, job.tenant_id)
        source = (
            await session.execute(
                select(KnowledgeCollectionSource).where(
                    KnowledgeCollectionSource.id == source_id,
                    KnowledgeCollectionSource.tenant_id == job.tenant_id,
                )
            )
        ).scalars().first()
        if source is None:
            raise PermanentJobError(
                "knowledge_source_missing",
                "the source does not exist in this job's tenant",
            )

        report = await sync_source(session, source, force=bool(payload.get("force")))

    if report.ok:
        return ExecutionResult.ok(
            f"synced {report.source_id}: {report.ingested} new, "
            f"{report.reused} reused, {report.failed} failed"
        )
    if report.retryable:
        raise RetryableJobError("knowledge_source_transient", report.error)
    return ExecutionResult.permanent("knowledge_source_failed", report.error)


async def enqueue_source_sync(session: AsyncSession, source: KnowledgeCollectionSource, *,
                             force: bool = False, tenant=None):
    """Queue a sync for one source inside the caller's transaction.

    The idempotency key carries the ``force`` flag: a normal enqueue for a
    source already queued is the same logical job, while an operator's
    "sync now" must actually run again.
    """
    from app.jobs.queue import enqueue

    if source.tenant_id is None:
        raise ValueError("a knowledge source must belong to a tenant")
    organization_id = getattr(tenant, "organization_id", None)
    job, created = await enqueue(
        session,
        tenant_id=source.tenant_id,
        organization_id=organization_id,
        job_type=JobType.KNOWLEDGE_SOURCE_SYNC,
        idempotency_key=f"knowledge.source_sync:{source.id}:{'force' if force else 'auto'}",
        payload={"source_id": str(source.id)},
        max_attempts=4,
    )
    return job, created


__all__ = [
    "CREDENTIAL_PROVIDERS",
    "SyncReport",
    "enqueue_source_sync",
    "handle_knowledge_source_sync",
    "load_credentials",
    "sync_source",
]
