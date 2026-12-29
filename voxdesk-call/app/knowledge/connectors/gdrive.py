"""Google Drive folder as a knowledge source.

Reuses ``app.integrations.gdrive.client`` for every request shape
(``list_folder``, ``delta``, ``export_query``, ``media_query``,
``start_page_token``) and ``app.integrations.gdrive.mapping.plan`` to decide
what a Drive mime type becomes after export. Nothing about the Drive API is
re-implemented here; this module only turns Drive's answers into
``SourceItem`` objects and keeps the cursor.

Sync shape:

* **First pass** (no stored cursor): take a ``startPageToken`` *and* list the
  folder, so the first sync actually ingests the existing files. The token is
  stored as the cursor.
* **Later passes**: ``changes.list`` from the cursor. Only what changed is
  fetched, and removals are reported so the job can archive those documents.
  ``newStartPageToken`` becomes the new cursor.

Files whose type we cannot ingest (a Drive folder, a Figma file, a video) are
skipped rather than failed: one unsupported file in a shared folder must not
stop a 400-file sync. Google-native docs are exported (Docs/Sheets/Slides ->
text/CSV); binaries are downloaded with ``alt=media``.
"""
from __future__ import annotations

from typing import Any, ClassVar, Mapping
from urllib.parse import urlsplit

from app.integrations.gdrive import client as drive
from app.integrations.gdrive.mapping import FOLDER_MIME, plan
from app.knowledge.connectors.base import (
    ChangeSet,
    ConnectorContext,
    ConnectorError,
    SourceItem,
    ensure_json_response,
)


def _json_get(context: ConnectorContext):
    """Adapt the connector transport to the ``HttpGet`` the Drive client wants."""

    async def get(url: str, headers: Mapping[str, str]) -> Mapping[str, Any]:
        response = await context.transport().get(url, headers=headers)
        return ensure_json_response(response)

    return get


class DriveConnector:
    """``source_type == "gdrive"``: one folder (or ``root``), incremental."""

    source_type: ClassVar[str] = "gdrive"
    requires_credentials: ClassVar[bool] = True

    def __init__(self, context: ConnectorContext) -> None:
        self.context = context

    # ------------------------------------------------------------- helpers ---

    def _folder_id(self) -> str:
        raw = (self.context.source_id or self.context.uri or "").strip()
        if not raw:
            return "root"
        # An operator may paste a folder URL. The id is the last path segment;
        # this is URL parsing of what they pasted, not a guessed endpoint.
        if raw.startswith("http://") or raw.startswith("https://"):
            parts = urlsplit(raw)
            segments = [s for s in parts.path.split("/") if s]
            if "folders" in segments:
                index = segments.index("folders")
                if index + 1 < len(segments):
                    return segments[index + 1]
            raise ConnectorError("that Drive URL does not contain a folder id")
        return raw

    def _item(self, file: drive.DriveFile) -> SourceItem | None:
        if file.mime_type == FOLDER_MIME:
            return None
        try:
            export = plan(file.mime_type)
        except ValueError:
            return None
        if not export.ingestable:
            return None
        return SourceItem(
            external_id=file.id,
            title=file.name or file.id,
            filename=self._filename(file, export.export_as),
            mime=export.ingest_mime or file.mime_type,
            uri=f"gdrive://{file.id}",
            data=None,
            modified_at=file.modified_time or None,
            metadata={
                "drive_file_id": file.id,
                "drive_mime_type": file.mime_type,
                "drive_modified_time": file.modified_time,
            },
        )

    @staticmethod
    def _filename(file: drive.DriveFile, export_as: str | None) -> str:
        name = (file.name or file.id).strip() or file.id
        if export_as and "." not in name.rsplit("/", 1)[-1]:
            name = f"{name}.{export_as.split('/')[-1]}"
        return name[:200]

    # -------------------------------------------------------------- contract --

    async def list_changes(self, cursor: str | None) -> ChangeSet:
        token = self.context.token()
        get = _json_get(self.context)

        if cursor:
            try:
                result = await drive.delta(token=token, get=get, page_token=cursor)
            except drive.DriveError as exc:
                raise ConnectorError(str(exc)) from exc
            items = tuple(
                item for item in (self._item(f) for f in result.files) if item is not None
            )
            return ChangeSet(
                items=items[: self.context.max_items],
                next_cursor=result.next_page_token or cursor,
                removed=tuple(result.removed),
            )

        # First pass: a delta feed has to start somewhere.
        try:
            start = await drive.start_page_token(token=token, get=get)
        except drive.DriveError as exc:
            raise ConnectorError(str(exc)) from exc

        folder = self._folder_id()
        collected: list[SourceItem] = []
        page_token: str | None = None
        while len(collected) < self.context.max_items:
            try:
                files, page_token = await drive.list_folder(
                    token=token, get=get, folder_id=folder, page_token=page_token
                )
            except drive.DriveError as exc:
                raise ConnectorError(str(exc)) from exc
            for file in files:
                item = self._item(file)
                if item is not None:
                    collected.append(item)
                if len(collected) >= self.context.max_items:
                    break
            if not page_token:
                break
        return ChangeSet(items=tuple(collected), next_cursor=start)

    async def fetch(self, item: SourceItem) -> bytes:
        token = self.context.token()
        file_id = str(item.metadata.get("drive_file_id") or item.external_id)
        try:
            export = plan(str(item.metadata.get("drive_mime_type") or item.mime))
        except ValueError as exc:
            raise ConnectorError("that Drive item is not an ingestible file") from exc

        url = (
            drive.export_query(file_id, export.export_as)
            if export.export_as
            else drive.media_query(file_id)
        )
        response = await self.context.transport().get(
            url, headers={"Authorization": f"Bearer {token}"}
        )
        if response.status == 401 or response.status == 403:
            raise ConnectorError(
                "Drive rejected the stored credential; reconnect the source"
            )
        if response.status == 404:
            raise ConnectorError("the Drive file was deleted before it was downloaded")
        if response.status >= 500 or response.status == 429:
            raise ConnectorError(
                f"Drive returned HTTP {response.status} for the download", retryable=True
            )
        if response.status >= 400:
            raise ConnectorError(
                f"Drive returned HTTP {response.status} for the download"
            )
        return response.content


__all__ = ["DriveConnector"]
