"""Notion page (or the pages inside a parent page) as a knowledge source.

Only documented ``GET`` endpoints are used, so the connector needs no
request-body handling and stays inside the connector's ``get``-only transport:

* ``GET /v1/blocks/{id}/children`` — the child blocks of a page, paginated with
  ``start_cursor``. A child page appears here as a ``child_page`` block.
* ``GET /v1/pages/{id}`` — used only to read ``last_edited_time``, which is the
  incremental watermark. Notion exposes no "changed since" query, so the
  watermark is applied client-side; that is the documented behaviour, not a
  workaround, and it is why the item list is bounded.

Blocks are rendered to Markdown, which the existing pipeline ingests as
``text/markdown``: headings, list items, quotes, code, to-dos and paragraph
text. Unsupported block types (embeds, files, synced blocks) contribute their
plain-text caption where Notion gives one and are otherwise skipped — never
guessed at.

Incremental shape: ``cursor`` is the ISO-8601 ``last_edited_time`` of the most
recent page seen. Pages at or before it are skipped.
"""
from __future__ import annotations

import re
from typing import Any, ClassVar, Mapping
from urllib.parse import urlsplit

from app.knowledge.connectors.base import (
    ChangeSet,
    ConnectorContext,
    ConnectorError,
    SourceItem,
    ensure_json_response,
)

API_BASE = "https://api.notion.com/v1"

#: Notion pins its response shape to this header. Without it the API answers
#: with the oldest supported version, which silently drops newer block types.
NOTION_VERSION = "2022-06-28"

#: A Notion id is 32 hex characters, with or without dashes.
_ID_RE = re.compile(r"([0-9a-fA-F]{32})")

#: Blocks whose children are rendered inline under the parent.
_CONTAINERS = frozenset({"paragraph", "heading_1", "heading_2", "heading_3",
                         "bulleted_list_item", "numbered_list_item", "quote",
                         "toggle", "callout", "template"})

_MAX_DEPTH = 3


def extract_page_id(raw: str) -> str:
    """Accept a bare id, a dashed id or a pasted Notion URL."""
    value = (raw or "").strip()
    if not value:
        raise ConnectorError("this Notion source has no page id")
    if value.startswith("http://") or value.startswith("https://"):
        parts = urlsplit(value)
        # The id is the last path segment, optionally followed by a title slug.
        candidates = [segment for segment in parts.path.split("/") if segment]
        for candidate in reversed(candidates):
            match = _ID_RE.search(candidate)
            if match:
                return match.group(1)
        raise ConnectorError("that Notion URL does not contain a page id")
    match = _ID_RE.search(value.replace("-", ""))
    if not match:
        raise ConnectorError("that Notion id is not a 32-character page id")
    return match.group(1)


def _rich_text(block: Mapping[str, Any]) -> str:
    payload = block.get("rich_text") or block.get("title") or []
    if not isinstance(payload, list):
        return ""
    parts: list[str] = []
    for span in payload:
        if not isinstance(span, Mapping):
            continue
        text = span.get("plain_text")
        if text is None:
            text = (span.get("text") or {}).get("content")
        if text:
            parts.append(str(text))
    return "".join(parts)


def render_blocks(blocks: list[Mapping[str, Any]], *, depth: int = 0) -> str:
    """Render Notion blocks to Markdown. Deterministic, no network."""
    lines: list[str] = []
    for block in blocks:
        kind = str(block.get("type") or "")
        payload = block.get(kind) or {}
        if not isinstance(payload, Mapping):
            payload = {}
        text = _rich_text(payload)

        if kind == "heading_1":
            lines.append(f"# {text}".rstrip())
        elif kind == "heading_2":
            lines.append(f"## {text}".rstrip())
        elif kind == "heading_3":
            lines.append(f"### {text}".rstrip())
        elif kind == "bulleted_list_item":
            lines.append(f"- {text}".rstrip())
        elif kind == "numbered_list_item":
            lines.append(f"1. {text}".rstrip())
        elif kind == "to_do":
            mark = "x" if payload.get("checked") else " "
            lines.append(f"- [{mark}] {text}".rstrip())
        elif kind == "quote":
            lines.append(f"> {text}".rstrip())
        elif kind == "code":
            lines.append(f"```{payload.get('language') or ''}")
            lines.append(text)
            lines.append("```")
        elif kind == "callout":
            lines.append(f"> {text}".rstrip())
        elif kind in {"paragraph", "toggle", "template"}:
            lines.append(text)
        elif kind == "child_page":
            # Only rendered when the caller asked for the page itself; the
            # sync lists child pages individually so each becomes a document.
            lines.append(f"## {text}".rstrip())
        elif kind == "divider":
            lines.append("---")
        elif text:
            # Unknown type with readable text (embed captions, bookmarks).
            lines.append(text)

        children = block.get("children")
        if isinstance(children, list) and children and kind in _CONTAINERS and depth < _MAX_DEPTH:
            rendered = render_blocks(children, depth=depth + 1)
            if rendered:
                lines.append(rendered)

    cleaned = [line for line in lines if line is not None]
    return "\n\n".join(line for line in cleaned if line.strip())


class NotionConnector:
    """``source_type == "notion"``: one page, or the child pages under it."""

    source_type: ClassVar[str] = "notion"
    requires_credentials: ClassVar[bool] = True

    def __init__(self, context: ConnectorContext) -> None:
        self.context = context

    # ------------------------------------------------------------- helpers ---

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.context.token()}",
            "Notion-Version": NOTION_VERSION,
        }

    async def _get(self, url: str) -> Any:
        response = await self.context.transport().get(url, headers=self._headers())
        return ensure_json_response(response)

    async def _blocks(self, block_id: str) -> list[Mapping[str, Any]]:
        blocks: list[Mapping[str, Any]] = []
        start_cursor: str | None = None
        while True:
            url = f"{API_BASE}/blocks/{block_id}/children?page_size=100"
            if start_cursor:
                url += f"&start_cursor={start_cursor}"
            payload = await self._get(url)
            page = payload.get("results") or []
            blocks.extend([b for b in page if isinstance(b, Mapping)])
            if not payload.get("has_more"):
                break
            start_cursor = payload.get("next_cursor")
            if not start_cursor:
                break
        return blocks

    async def _last_edited(self, page_id: str) -> str:
        payload = await self._get(f"{API_BASE}/pages/{page_id}")
        return str(payload.get("last_edited_time") or "")

    @staticmethod
    def _title_of(block: Mapping[str, Any]) -> str:
        payload = block.get("child_page") or {}
        if isinstance(payload, Mapping) and payload.get("title"):
            return str(payload["title"])
        return "Untitled"

    # -------------------------------------------------------------- contract --

    async def list_changes(self, cursor: str | None) -> ChangeSet:
        root = extract_page_id(self.context.source_id or self.context.uri)
        blocks = await self._blocks(root)

        child_pages = [b for b in blocks if str(b.get("type")) == "child_page"]
        items: list[SourceItem] = []
        newest = cursor or ""

        if not child_pages:
            # The source *is* the page: one document.
            markdown = render_blocks(blocks)
            edited = await self._last_edited(root)
            newest = max(newest, edited)
            if markdown.strip() and (cursor is None or edited > cursor):
                items.append(
                    SourceItem(
                        external_id=root,
                        title=self._title_of({"child_page": {"title": "Notion page"}}),
                        filename=f"notion-{root[:8]}.md",
                        mime="text/markdown",
                        uri=f"notion://{root}",
                        data=markdown.encode("utf-8"),
                        modified_at=edited or None,
                        metadata={"notion_page_id": root},
                    )
                )
            return ChangeSet(items=tuple(items), next_cursor=newest or None)

        for child in child_pages[: self.context.max_items]:
            page_id = str(child.get("id") or "")
            if not page_id:
                continue
            edited = await self._last_edited(page_id)
            newest = max(newest, edited)
            if cursor is not None and edited and edited <= cursor:
                continue
            page_blocks = await self._blocks(page_id)
            title = self._title_of(child)
            markdown = render_blocks(page_blocks)
            if not markdown.strip():
                continue
            items.append(
                SourceItem(
                    external_id=page_id,
                    title=title,
                    filename=f"notion-{page_id[:8]}.md",
                    mime="text/markdown",
                    uri=f"notion://{page_id}",
                    data=markdown.encode("utf-8"),
                    modified_at=edited or None,
                    metadata={"notion_page_id": page_id, "notion_parent_id": root},
                )
            )
        return ChangeSet(items=tuple(items), next_cursor=newest or cursor)

    async def fetch(self, item: SourceItem) -> bytes:
        if item.data is not None:
            return item.data
        page_id = str(item.metadata.get("notion_page_id") or item.external_id)
        markdown = render_blocks(await self._blocks(page_id))
        return markdown.encode("utf-8")


__all__ = ["NotionConnector", "extract_page_id", "render_blocks"]
