"""A single web page as a knowledge source.

Deliberately **not** a crawler. ``app.knowledge.url_ingest.crawl`` already
crawls a site (depth, same-host queue, per-page document creation) and is
reached through ``POST /api/knowledge/urls``. This connector exists so that a
URL added as a *collection source* is fetched, ingested and marked ``synced``
by the same worker/cursor machinery the Drive and Notion sources use.

Safety is inherited, not re-invented: the fetch goes through
``ConnectorContext.transport()``, which is ``HttpxFetcher`` in production —
the same ``app.core.ssrf`` static + resolving guard ``url_ingest.crawl`` uses,
the same "no redirects" rule, the same 20 MB ceiling and the same 10 s timeout.
Normalisation is ``url_ingest.canonicalize``, so a source added as
``HTTPS://Example.COM/`` and one added as ``https://example.com`` produce the
same document identity.
"""
from __future__ import annotations

from typing import ClassVar

from app.knowledge.connectors.base import (
    ChangeSet,
    ConnectorContext,
    ConnectorError,
    SourceItem,
)
from app.knowledge.url_ingest import CrawlError, canonicalize, html_to_text

#: Extensions we accept from a URL source. A URL that serves a PDF is still a
#: document; a URL that serves an executable is not, and the pipeline's own
#: magic-byte detection would reject it anyway — this only decides the
#: filename hint, it never overrides detection.
_EXTENSIONS = {
    ".pdf": "application/pdf",
    ".html": "text/html",
    ".htm": "text/html",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class UrlConnector:
    """``source_type == "url"``: one page, one document, one cursor."""

    source_type: ClassVar[str] = "url"
    requires_credentials: ClassVar[bool] = False

    def __init__(self, context: ConnectorContext) -> None:
        self.context = context

    def _url(self) -> str:
        raw = (self.context.uri or self.context.source_id or "").strip()
        if not raw:
            raise ConnectorError("this URL source has no URL")
        try:
            return canonicalize(raw)
        except CrawlError as exc:
            raise ConnectorError("the source URL is malformed") from exc

    async def list_changes(self, cursor: str | None) -> ChangeSet:
        url = self._url()
        response = await self.context.transport().get(url)
        if response.status >= 400:
            raise ConnectorError(
                f"the page returned HTTP {response.status}",
                retryable=response.status >= 500 or response.status == 429,
            )

        path = url.split("?", 1)[0]
        suffix = ""
        for candidate in _EXTENSIONS:
            if path.lower().endswith(candidate):
                suffix = candidate
                break
        content_type = response.content_type
        body = response.content

        # A web page is *HTML*, and the ingestion pipeline refuses HTML on
        # purpose (``.html`` is in ``DANGEROUS_EXTENSIONS``, and ``text/html``
        # names no extractor). Handing it raw HTML meant every URL source was
        # rejected as an unsupported file type — it stayed ``pending`` forever.
        # The page's text is what a knowledge source is for, so it is rendered
        # here by the same parser the site crawler uses.
        is_html = "html" in content_type or suffix in {".html", ".htm"} or (
            not suffix and not content_type
        )
        if is_html:
            body = html_to_text(response.content).encode("utf-8")
            mime = "text/markdown"
            filename = (path.rsplit("/", 1)[-1] or "page").rsplit(".", 1)[0] + ".txt"
        else:
            mime = _EXTENSIONS.get(suffix) or content_type or "text/plain"
            filename = (path.rsplit("/", 1)[-1] or "page") + ("" if path.endswith(suffix) else suffix)

        if not body.strip():
            raise ConnectorError("the page has no readable text")

        item = SourceItem(
            external_id=url,
            title=url,
            filename=filename[:200],
            mime=mime,
            uri=url,
            data=body,
            modified_at=str(response.headers.get("last-modified") or "") or None,
            metadata={"source_url": url},
        )
        # The page body is its own cursor: re-syncing identical content is
        # deduplicated by content hash in `knowledge.ingest`, so the connector
        # does not need a provider cursor to stay idempotent.
        return ChangeSet(items=(item,), next_cursor=None)

    async def fetch(self, item: SourceItem) -> bytes:
        if item.data is None:
            raise ConnectorError("this URL item carries no body")
        return item.data


__all__ = ["UrlConnector"]
