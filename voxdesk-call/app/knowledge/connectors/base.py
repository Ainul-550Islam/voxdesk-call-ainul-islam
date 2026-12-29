"""The connector contract behind a knowledge-collection source.

A knowledge source row says *where* content lives (``source_type`` +
``source_id`` + ``uri``). A connector turns that row into bytes that the
existing ingestion pipeline can store, extract, chunk and embed — nothing more.
It does not write documents itself: ``app.knowledge.sync_jobs`` owns that, so
every source type lands in the same, already-tested ``create_document`` /
``process_document`` path.

Three properties matter and each is enforced here rather than in prose:

* **Bounded.** Every connector has a page/item limit, a per-response byte
  limit and a request timeout. A source that points at a 10 000-file Drive
  folder must not turn one job into an unbounded crawl.
* **Fail closed on transport.** ``HttpxFetcher`` refuses a URL that resolves
  to a private, loopback, link-local or metadata address (the same
  ``app.core.ssrf`` guard the URL crawler uses), refuses redirects so a
  credential is never replayed to an unvalidated hop, and converts every
  transport failure into ``ConnectorError`` with a safe message. A connector
  therefore never has to think about SSRF and can never leak an ``httpx``
  exception into a job.
* **Injectable.** ``ConnectorContext.fetcher`` is a protocol, so the tests
  drive each connector with a scripted fake instead of a network, and a
  caller can supply a pooled client.

``fetch()`` is separate from ``list_changes()`` on purpose: listing a Drive
folder tells you *what* changed without downloading a single byte, and the job
then downloads one item at a time through ``fetch()``. A connector that already
has the bytes (URL, Notion page blocks) returns them from ``list_changes`` and
``fetch()`` stays a no-op returning those bytes.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any, ClassVar, Mapping, Protocol, runtime_checkable

import httpx

from app.core.ssrf import (
    OutboundUrlError,
    validate_outbound_url,
    validate_resolved_outbound_url,
)

#: No single response may exceed this. It matches the knowledge upload ceiling
#: so a source cannot smuggle in a document the pipeline would reject anyway.
MAX_RESPONSE_BYTES = 20 * 1024 * 1024

#: Per-request ceiling. A connector that hangs is worse than one that fails.
REQUEST_TIMEOUT_SECONDS = 10.0

#: How many items one sync pass may produce. The cursor makes the next pass
#: continue where this one stopped, so the cap is a bound, not a truncation.
MAX_ITEMS_PER_SYNC = 200


class ConnectorError(Exception):
    """A connector failure with a message that is safe to store on the row.

    ``retryable`` tells the sync job whether the job infrastructure should try
    again. A missing credential or a 404 is permanent; a timeout is not.
    """

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message[:500])
        self.retryable = retryable


@dataclass(frozen=True)
class HttpResponse:
    """The slice of an HTTP response a connector is allowed to use."""

    status: int
    headers: Mapping[str, str]
    content: bytes

    def json(self) -> Any:
        import json

        try:
            return json.loads(self.content.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ConnectorError("the source returned a body that is not JSON") from exc

    @property
    def content_type(self) -> str:
        return str(self.headers.get("content-type") or "").split(";", 1)[0].strip().lower()


@runtime_checkable
class HttpFetcher(Protocol):
    """Exactly one method, so a fake is three lines and a pool is possible."""

    async def get(
        self, url: str, *, headers: Mapping[str, str] | None = None
    ) -> HttpResponse: ...


class HttpxFetcher:
    """The production fetcher: SSRF-guarded, no redirects, bounded, timed out."""

    def __init__(
        self,
        *,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        max_bytes: int = MAX_RESPONSE_BYTES,
        require_https: bool = True,
    ) -> None:
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.require_https = require_https

    async def get(
        self, url: str, *, headers: Mapping[str, str] | None = None
    ) -> HttpResponse:
        try:
            validate_outbound_url(url, require_https=self.require_https)
            # The static check passes for a hostname; the resolving check is
            # what catches "internal.example.com -> 10.0.0.5". Both run before
            # any byte leaves the process.
            await validate_resolved_outbound_url(url, require_https=self.require_https)
        except OutboundUrlError as exc:
            raise ConnectorError(
                "the source URL is not an allowed outbound destination"
            ) from exc

        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=False,
                headers={"User-Agent": "VoxDeskKnowledgeSync/1.0"},
            ) as client:
                response = await client.get(url, headers=dict(headers or {}))
        except httpx.TimeoutException as exc:
            raise ConnectorError("the source timed out", retryable=True) from exc
        except httpx.HTTPError as exc:
            # type() only: an httpx message can carry the full URL, and a URL
            # can carry a token in its query string.
            raise ConnectorError(
                f"the source connection failed ({type(exc).__name__})",
                retryable=True,
            ) from exc

        if 300 <= response.status_code < 400:
            raise ConnectorError(
                f"the source redirected (HTTP {response.status_code}); "
                "redirects are not followed"
            )
        if len(response.content) > self.max_bytes:
            raise ConnectorError("the source response exceeds the knowledge file limit")
        return HttpResponse(
            status=response.status_code,
            headers=dict(response.headers),
            content=response.content,
        )


@dataclass(frozen=True)
class SourceItem:
    """One ingestible unit produced by a connector.

    ``data`` is populated when listing already had to download the body
    (URL, Notion blocks); otherwise it stays ``None`` and the job calls
    ``fetch()``. ``external_id`` is the provider's stable id — the sync job
    records it in the document metadata so an operator can trace a chunk back
    to the file it came from.
    """

    external_id: str
    title: str
    filename: str
    mime: str
    uri: str
    data: bytes | None = None
    modified_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChangeSet:
    """What one listing pass produced.

    ``next_cursor`` is persisted on the source row, so the next sync is
    incremental. ``removed`` carries provider ids that no longer exist; the
    sync job archives those documents rather than purging them.
    """

    items: tuple[SourceItem, ...] = ()
    next_cursor: str | None = None
    removed: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConnectorContext:
    """Everything a connector may know. Note what is absent: no session.

    A connector cannot query, cannot widen its own scope and cannot read
    another tenant's anything, because it holds no handle capable of it.
    """

    tenant_id: uuid.UUID
    source_type: str
    source_id: str
    uri: str
    credentials: Mapping[str, Any] = field(default_factory=dict)
    config: Mapping[str, Any] = field(default_factory=dict)
    fetcher: HttpFetcher | None = None
    max_items: int = MAX_ITEMS_PER_SYNC

    def transport(self) -> HttpFetcher:
        return self.fetcher or HttpxFetcher()

    def token(self, key: str = "access_token") -> str:
        value = str(self.credentials.get(key) or "").strip()
        if not value:
            raise ConnectorError(
                f"this source needs a {key.replace('_', ' ')}; connect the "
                "provider first",
                retryable=False,
            )
        return value

    def __repr__(self) -> str:
        # A context in a traceback must not print a bearer token.
        return (
            f"ConnectorContext(tenant_id={self.tenant_id!r}, "
            f"source_type={self.source_type!r}, "
            f"credential_keys={sorted(self.credentials)!r})"
        )


@runtime_checkable
class SourceConnector(Protocol):
    """What a source type has to implement."""

    source_type: ClassVar[str]
    requires_credentials: ClassVar[bool]

    def __init__(self, context: ConnectorContext) -> None: ...

    async def list_changes(self, cursor: str | None) -> ChangeSet: ...

    async def fetch(self, item: SourceItem) -> bytes: ...


def ensure_json_response(response: HttpResponse) -> Any:
    """Reject a non-2xx or a non-JSON body with one safe message.

    Every cloud connector needs this and none of them should be writing its
    own status handling — a provider that answers 401 must produce a
    permanent, human-readable failure rather than a traceback in a job log.
    """
    if response.status == 401 or response.status == 403:
        raise ConnectorError(
            "the provider rejected the stored credential; reconnect the source"
        )
    if response.status == 404:
        raise ConnectorError("the source no longer exists at the provider")
    if response.status == 429:
        raise ConnectorError("the provider rate-limited the sync", retryable=True)
    if response.status >= 500:
        raise ConnectorError(
            f"the provider returned HTTP {response.status}", retryable=True
        )
    if response.status >= 400:
        raise ConnectorError(f"the provider returned HTTP {response.status}")
    return response.json()


__all__ = [
    "ChangeSet",
    "ConnectorContext",
    "ConnectorError",
    "HttpFetcher",
    "HttpResponse",
    "HttpxFetcher",
    "MAX_ITEMS_PER_SYNC",
    "MAX_RESPONSE_BYTES",
    "REQUEST_TIMEOUT_SECONDS",
    "SourceConnector",
    "SourceItem",
    "ensure_json_response",
]
