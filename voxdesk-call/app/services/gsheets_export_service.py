# File: app/services/gsheets_export_service.py — F11: the DB and credential half
"""Resolve a tenant's Google Sheet connection and append one lead to it.

The client in `app/integrations/gsheets.py` knows nothing about tenants,
databases or credentials; this module is the only place those three meet.

Where the configuration lives
-----------------------------
`int2_connections` (`app/db/integrations_v2_models.py`) already models "this
tenant connected this provider": a provider string, a category, a status, a
`config_json` and an encrypted-with-AAD credential bundle. F11 adds a provider
row named ``google_sheets`` rather than a fourth settings table, so one install
list shows Drive, Sheets and everything else together.

The credential is **never** read from an environment variable per tenant: it comes
from `connection_store.load_runtime_context()`, which decrypts a bundle bound by
associated data to this tenant and this provider. A bundle copied from another
tenant fails to decrypt rather than appending rows into a different customer's
sheet.

What the service does *not* do
------------------------------
It does not retry. A failed append returns a typed error with ``retryable`` set,
and the caller (an operator action today, a job later) decides. A silent retry
loop around a write into somebody's spreadsheet is how one lead becomes three.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import log
from app.db.integrations_v2_models import IntegrationConnection
from app.db.models import Lead
from app.integrations import gsheets
from app.integrations.gsheets import SheetError
from app.integrations_v2.core.connection_store import load_runtime_context

#: The provider string this feature owns in `int2_connections`.
PROVIDER = "google_sheets"
#: `int2_connections.category` has a CHECK constraint; Google Workspace is "collab".
CATEGORY = "collab"
#: Where a fresh sheet's tab usually is. A connection may name another.
DEFAULT_SHEET_TITLE = "Leads"

GSHEETS_NOT_CONNECTED = "GSHEETS_NOT_CONNECTED"
GSHEETS_CONFIG_INVALID = "GSHEETS_CONFIG_INVALID"


@dataclass(frozen=True)
class SheetTarget:
    """Everything needed to write one row, and nothing secret."""

    connection_id: uuid.UUID
    spreadsheet_id: str
    sheet_title: str
    columns: tuple[str, ...]
    value_input_option: str = "RAW"

    def as_dict(self) -> dict[str, Any]:
        return {
            "connection_id": str(self.connection_id),
            "spreadsheet": gsheets.redact_ref(self.spreadsheet_id),
            "sheet_title": self.sheet_title,
            "columns": list(self.columns),
            "value_input_option": self.value_input_option,
        }


def sheet_target(row: IntegrationConnection) -> SheetTarget:
    """Read and validate the target out of a connection's `config_json`.

    Validated eagerly (id shape, sheet title, column vocabulary) so a typo is a 422
    at configuration time rather than a first-lead failure in production.
    """
    config = dict(row.config_json or {})
    raw_id = config.get("spreadsheet_id") or config.get("spreadsheet") or ""
    config_columns = config.get("columns") or list(gsheets.DEFAULT_COLUMNS)
    try:
        spreadsheet_id = gsheets.validate_spreadsheet_id(raw_id)
        sheet_title = config.get("sheet_title") or DEFAULT_SHEET_TITLE
        gsheets.quote_title(sheet_title)  # validation only
        columns = tuple(gsheets.header_values(list(config_columns)))
        value_input_option = str(config.get("value_input_option") or "RAW")
        if value_input_option not in gsheets.VALUE_INPUT_OPTIONS:
            raise SheetError(
                GSHEETS_CONFIG_INVALID,
                f"value_input_option must be one of {', '.join(gsheets.VALUE_INPUT_OPTIONS)}.",
            )
    except SheetError as exc:
        raise SheetError(GSHEETS_CONFIG_INVALID, f"{exc.code}: {exc.message}") from exc
    return SheetTarget(
        connection_id=row.id,
        spreadsheet_id=spreadsheet_id,
        sheet_title=str(sheet_title),
        columns=columns,
        value_input_option=value_input_option,
    )


async def resolve_connection(
    session: AsyncSession, tenant_id: uuid.UUID
) -> IntegrationConnection:
    """The tenant's active Sheets connection, or a 409 that says what to do."""
    row = (
        await session.execute(
            select(IntegrationConnection)
            .where(
                IntegrationConnection.tenant_id == tenant_id,
                IntegrationConnection.provider == PROVIDER,
            )
            .order_by(IntegrationConnection.created_at.asc())
        )
    ).scalars().first()
    if row is None:
        raise SheetError(
            GSHEETS_NOT_CONNECTED,
            "This tenant has no Google Sheets connection. Connect one before appending leads.",
            status_code=409,
        )
    if row.status not in ("active", "pending"):
        raise SheetError(
            GSHEETS_NOT_CONNECTED,
            f"The Google Sheets connection is {row.status}; reconnect it before appending leads.",
            status_code=409,
        )
    return row


async def has_connection(session: AsyncSession, tenant_id: uuid.UUID) -> bool:
    """Cheap "is this tenant wired to a sheet?" — no decryption, no config parsing.

    Called on every lead capture to decide whether to write a job at all. Keeping
    it to one indexed ``EXISTS`` is what makes the automatic path affordable: a
    tenant that has never connected Sheets pays one boolean query per lead and
    gets no queued work.
    """
    found = (
        await session.execute(
            select(IntegrationConnection.id).where(
                IntegrationConnection.tenant_id == tenant_id,
                IntegrationConnection.provider == PROVIDER,
                IntegrationConnection.status.in_(("active", "pending")),
            ).limit(1)
        )
    ).scalar_one_or_none()
    return found is not None


async def resolve_target(
    session: AsyncSession, tenant_id: uuid.UUID
) -> tuple[IntegrationConnection, SheetTarget]:
    row = await resolve_connection(session, tenant_id)
    return row, sheet_target(row)


def access_token(row: IntegrationConnection) -> str:
    """The decrypted access token for this connection, or a typed 409.

    A missing credential is a *configuration* state, not an API failure: the
    operator has to reconnect. Returning it as a 409 keeps it out of the retry
    path, where it would hammer Google with a token that will never appear.
    """
    if not (row.token_secret_ref or "").strip():
        raise SheetError(
            gsheets.GSHEETS_TOKEN_MISSING,
            "The Google Sheets connection has no stored access token; reconnect it.",
            status_code=409,
        )
    context = load_runtime_context(row)
    credentials = dict(getattr(context, "credentials", {}) or {})
    token = str(
        credentials.get("access_token")
        or credentials.get("accessToken")
        or credentials.get("token")
        or ""
    ).strip()
    if not token:
        raise SheetError(
            gsheets.GSHEETS_TOKEN_MISSING,
            "The stored Google credential bundle has no access token; reconnect it.",
            status_code=409,
        )
    return token


def _record_health(row: IntegrationConnection, *, ok: bool, error: str = "") -> None:
    """Record the outcome on the connection, so "is this working?" has an answer.

    ``last_error`` holds the **code** (and at most a short suffix the caller chose),
    never Google's response body: that body quotes the spreadsheet id and the sheet
    title, and this column is rendered verbatim in the settings list.
    """
    row.last_health_at = datetime.now(timezone.utc)
    row.last_health_ok = bool(ok)
    row.last_error = "" if ok else error[:500]


async def append_lead(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    lead: Lead,
    get: gsheets.HttpGet | None = None,
    post: gsheets.HttpPost | None = None,
) -> dict[str, Any]:
    """Append one lead to the tenant's sheet. Idempotent by lead id, per sheet."""
    row, target = await resolve_target(session, tenant_id)
    token = access_token(row)
    try:
        outcome = await gsheets.append_lead(
            get or gsheets.default_get,
            post or gsheets.default_post,
            token=token,
            spreadsheet_id=target.spreadsheet_id,
            sheet_title=target.sheet_title,
            columns=target.columns,
            lead=lead,
            value_input_option=target.value_input_option,
        )
    except SheetError as exc:
        # The code only. `exc.message` may quote the provider's own wording, which
        # can contain the spreadsheet id this column is shown next to.
        _record_health(row, ok=False, error=exc.code)
        await session.flush()
        log.warning(
            "gsheets.append_failed",
            tenant_id=str(tenant_id),
            spreadsheet=gsheets.redact_ref(target.spreadsheet_id),
            code=exc.code,
            retryable=exc.retryable,
        )
        raise

    _record_health(row, ok=True)
    await session.flush()
    result = outcome.result
    log.info(
        "gsheets.append",
        tenant_id=str(tenant_id),
        spreadsheet=gsheets.redact_ref(target.spreadsheet_id),
        status=outcome.status,
        updated_rows=result.updated_rows if result else 0,
    )
    return {
        "status": outcome.status,
        "lead_id": outcome.lead_id,
        "detail": outcome.detail,
        "spreadsheet": gsheets.redact_ref(target.spreadsheet_id),
        "sheet_title": target.sheet_title,
        "updated_range": result.updated_range if result else "",
        "updated_rows": result.updated_rows if result else 0,
        "updated_cells": result.updated_cells if result else 0,
    }


async def status(session: AsyncSession, tenant_id: uuid.UUID) -> dict[str, Any]:
    """The settings-screen view. Never includes the token or the full id."""
    row = (
        await session.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.tenant_id == tenant_id,
                IntegrationConnection.provider == PROVIDER,
            )
        )
    ).scalars().first()
    if row is None:
        return {
            "connected": False,
            "provider": PROVIDER,
            "has_credentials": False,
            "spreadsheet": "",
            "sheet_title": "",
            "columns": [],
            "last_health_ok": None,
            "last_health_at": None,
            "last_error": "",
        }
    try:
        target: dict[str, Any] = sheet_target(row).as_dict()
    except SheetError as exc:
        target = {"config_problem": f"{exc.code}: {exc.message}"}
    return {
        "connected": row.status in ("active", "pending"),
        "provider": PROVIDER,
        "status": row.status,
        "has_credentials": bool((row.token_secret_ref or "").strip()),
        "last_health_ok": row.last_health_ok,
        "last_health_at": row.last_health_at.isoformat() if row.last_health_at else None,
        "last_error": row.last_error,
        **target,
    }


__all__ = [
    "CATEGORY",
    "DEFAULT_SHEET_TITLE",
    "GSHEETS_CONFIG_INVALID",
    "GSHEETS_NOT_CONNECTED",
    "PROVIDER",
    "SheetTarget",
    "access_token",
    "append_lead",
    "has_connection",
    "resolve_connection",
    "resolve_target",
    "sheet_target",
    "status",
]
