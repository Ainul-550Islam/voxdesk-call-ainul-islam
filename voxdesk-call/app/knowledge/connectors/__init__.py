"""Knowledge-source connectors, one per ``source_type``.

The registry is the only place a ``source_type`` string becomes code. A row
whose type is not registered here cannot be synced, and the API says so with a
422 at creation time instead of accepting the row and leaving it ``pending``
forever — which is exactly the bug this package closes.

Adding a source type is a class plus a line in ``CONNECTORS``.
"""
from __future__ import annotations

from app.knowledge.connectors.base import (
    ChangeSet,
    ConnectorContext,
    ConnectorError,
    HttpFetcher,
    HttpResponse,
    HttpxFetcher,
    SourceConnector,
    SourceItem,
)
from app.knowledge.connectors.gdrive import DriveConnector
from app.knowledge.connectors.notion import NotionConnector
from app.knowledge.connectors.onedrive import OneDriveConnector
from app.knowledge.connectors.url import UrlConnector

CONNECTORS: dict[str, type] = {
    UrlConnector.source_type: UrlConnector,
    DriveConnector.source_type: DriveConnector,
    NotionConnector.source_type: NotionConnector,
    OneDriveConnector.source_type: OneDriveConnector,
}

#: Source types that are still accepted by the API but are not fetched by a
#: connector: an operator uploaded the content themselves and it is already in
#: the knowledge store. They are created ``synced`` rather than ``pending``, so
#: the UI never promises a sync that cannot happen.
MANUAL_SOURCE_TYPES = frozenset({"document", "api", "connector", "s3"})


class UnknownSourceType(KeyError):
    """No connector is registered for that ``source_type``."""


def supported_source_types() -> tuple[str, ...]:
    return tuple(sorted(CONNECTORS))


def is_manual_source_type(source_type: str) -> bool:
    return source_type in MANUAL_SOURCE_TYPES


def connector_class(source_type: str) -> type:
    try:
        return CONNECTORS[source_type]
    except KeyError as exc:
        raise UnknownSourceType(source_type) from exc


def get_connector(context: ConnectorContext):
    """Construct a connector for one source. Raises ``UnknownSourceType``."""
    return connector_class(context.source_type)(context)


def requires_credentials(source_type: str) -> bool:
    return bool(getattr(connector_class(source_type), "requires_credentials", False))


__all__ = [
    "CONNECTORS",
    "MANUAL_SOURCE_TYPES",
    "ChangeSet",
    "ConnectorContext",
    "ConnectorError",
    "DriveConnector",
    "HttpFetcher",
    "HttpResponse",
    "HttpxFetcher",
    "NotionConnector",
    "OneDriveConnector",
    "SourceConnector",
    "SourceItem",
    "UnknownSourceType",
    "UrlConnector",
    "connector_class",
    "get_connector",
    "is_manual_source_type",
    "requires_credentials",
    "supported_source_types",
]
