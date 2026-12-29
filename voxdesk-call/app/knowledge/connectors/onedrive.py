"""OneDrive / SharePoint drive as a knowledge source, via the Microsoft Graph
delta query.

Microsoft's documented incremental contract:

    GET https://graph.microsoft.com/v1.0/me/drive/root/delta
        -> { "value": [ items... ],
             "@odata.nextLink":  "...",   (more pages in this pass)
             "@odata.deltaLink": "..." }  (the cursor for the next pass)

A ``driveItem`` carrying a ``deleted`` facet is a removal, not a file. Files
carry a ``file`` facet, and Graph hands back a short-lived pre-authenticated
``@microsoft.graph.downloadUrl`` for the bytes — used in preference to
``/content`` because it is the documented way to fetch content without a
second redirect hop (and our transport refuses redirects).

The connector stores ``@odata.deltaLink`` as its cursor. If a pass stops early
because of the item cap, the leftover ``@odata.nextLink`` is *not* kept — the
next pass re-runs delta from the stored deltaLink, which is the documented
semantics: delta is "everything since", so nothing is lost by restarting the
enumeration.
"""
from __future__ import annotations

from typing import Any, ClassVar, Mapping
from urllib.parse import urlsplit

from app.knowledge.connectors.base import (
    ChangeSet,
    ConnectorContext,
    ConnectorError,
    SourceItem,
    ensure_json_response,
)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"

#: Graph mime types we can hand to the ingestion pipeline unchanged.
_INGESTIBLE_PREFIXES = ("text/", "application/pdf", "application/vnd.openxmlformats",
                        "application/json", "application/csv")


def _drive_path(source_id: str, uri: str) -> str:
    """``root``, a drive item id, or a path under the drive root."""
    raw = (source_id or uri or "").strip()
    if not raw or raw == "root":
        return "root"
    if raw.startswith("http://") or raw.startswith("https://"):
        parts = urlsplit(raw)
        segments = [s for s in parts.path.split("/") if s]
        # A OneDrive web URL has .../drive/root:/path/to/folder or .../folders/<id>
        if "folders" in segments:
            index = segments.index("folders")
            if index + 1 < len(segments):
                return f"items/{segments[index + 1]}"
        if "root:" in parts.path:
            tail = parts.path.split("root:", 1)[1].strip("/")
            return f"root:/{tail}:" if tail else "root"
        raise ConnectorError("that OneDrive URL does not contain a folder")
    if raw.startswith("items/"):
        return raw
    if raw.startswith("/"):
        return f"root:{raw}:"
    return f"items/{raw}"


class OneDriveConnector:
    """``source_type == "onedrive"``: a drive folder, incremental by deltaLink."""

    source_type: ClassVar[str] = "onedrive"
    requires_credentials: ClassVar[bool] = True

    def __init__(self, context: ConnectorContext) -> None:
        self.context = context

    # ------------------------------------------------------------- helpers ---

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.context.token()}"}

    async def _get(self, url: str) -> Any:
        response = await self.context.transport().get(url, headers=self._headers())
        return ensure_json_response(response)

    def _item(self, row: Mapping[str, Any]) -> SourceItem | None:
        if row.get("deleted"):
            return None
        file_facet = row.get("file")
        if not isinstance(file_facet, Mapping):
            return None  # a folder, or a package we cannot ingest
        mime = str(file_facet.get("mimeType") or "")
        if mime and not mime.startswith(_INGESTIBLE_PREFIXES):
            return None
        name = str(row.get("name") or row.get("id") or "")
        item_id = str(row.get("id") or "")
        if not item_id:
            return None
        download_url = str(row.get("@microsoft.graph.downloadUrl") or "")
        return SourceItem(
            external_id=item_id,
            title=name or item_id,
            filename=(name or f"{item_id}.txt")[:200],
            mime=mime or "text/plain",
            uri=str(row.get("webUrl") or f"onedrive://{item_id}"),
            data=None,
            modified_at=str(row.get("lastModifiedDateTime") or "") or None,
            metadata={
                "onedrive_item_id": item_id,
                "onedrive_download_url": download_url,
                "onedrive_etag": row.get("eTag"),
            },
        )

    # -------------------------------------------------------------- contract --

    async def list_changes(self, cursor: str | None) -> ChangeSet:
        path = _drive_path(self.context.source_id, self.context.uri)
        url = cursor or f"{GRAPH_BASE}/me/drive/{path}/delta"

        items: list[SourceItem] = []
        removed: list[str] = []
        next_cursor = cursor

        while url:
            payload = await self._get(url)
            for row in payload.get("value") or []:
                if not isinstance(row, Mapping):
                    continue
                if row.get("deleted"):
                    item_id = str(row.get("id") or "")
                    if item_id:
                        removed.append(item_id)
                    continue
                item = self._item(row)
                if item is not None and len(items) < self.context.max_items:
                    items.append(item)
            # A pass ends at deltaLink; nextLink means "more in this pass".
            delta_link = payload.get("@odata.deltaLink")
            if delta_link:
                next_cursor = str(delta_link)
                break
            next_link = payload.get("@odata.nextLink")
            if not next_link or len(items) >= self.context.max_items:
                break
            url = str(next_link)

        return ChangeSet(items=tuple(items), next_cursor=next_cursor, removed=tuple(removed))

    async def fetch(self, item: SourceItem) -> bytes:
        download_url = str(item.metadata.get("onedrive_download_url") or "")
        url = download_url or f"{GRAPH_BASE}/me/drive/items/{item.external_id}/content"
        # A downloadUrl is pre-authenticated; sending the bearer token to it is
        # unnecessary and would leak the credential to the storage host.
        headers = {} if download_url else self._headers()
        response = await self.context.transport().get(url, headers=headers)
        if response.status in (401, 403):
            raise ConnectorError(
                "OneDrive rejected the stored credential; reconnect the source"
            )
        if response.status == 404:
            raise ConnectorError("the OneDrive item was deleted before it was downloaded")
        if response.status >= 500 or response.status == 429:
            raise ConnectorError(
                f"OneDrive returned HTTP {response.status} for the download", retryable=True
            )
        if response.status >= 400:
            raise ConnectorError(
                f"OneDrive returned HTTP {response.status} for the download"
            )
        return response.content


__all__ = ["OneDriveConnector"]
