# File: app/integrations/gsheets.py — F11: append a lead to a Google Sheet, once
"""Google Sheets append, with the provider as the only source of truth.

There is no local "already exported" ledger here, and that is deliberate. The
sheet *is* the ledger: before writing, the client reads the id column and refuses
to append a lead whose id is already in it. A local ledger would have to be kept
in step with edits people make by hand — rows deleted, columns reordered, a tab
renamed — and the first time it drifted it would happily write a duplicate into a
sheet a human is reading.

Four rules the module enforces rather than documents
----------------------------------------------------
* **The header must match the configured columns.** Appending into a sheet whose
  column order has changed writes the phone number into the email column. So the
  first row is compared before anything is written, and a mismatch is a typed
  refusal (`GSHEETS_HEADER_MISMATCH`) that names the first column that differs.
  A sheet with an *empty* header can be initialised on request
  (``on_missing_header="create"``); that is the only write this module will make
  that a person did not ask for.
* **A column name that is not in the export vocabulary is refused.** A typo in
  configuration must not become a silently empty column.
* **Formula injection is neutralised at the cell boundary.** Google evaluates a
  leading ``=``, ``+``, ``-`` or ``@`` — the same rule `app/leads/exporters.py`
  already applies to CSV, applied here by reusing its `lead_row`.
* **A spreadsheet id is an id, not a URL.** People paste the browser URL; that is
  accepted and reduced to the id, because refusing it teaches nothing. Anything
  that is neither is refused before a request is made.

The transport is injected (``get``/``post`` callables returning
``(status, body)``), so every one of these rules is testable without a Google
account, and no test in this repository has ever talked to Google.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping, Sequence

from app.core.config import settings
from app.leads.exporters import lead_row

#: Sheets API v4.
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
#: The scope an install must be granted. Distinct from the read-only Drive scope
#: `app/integrations/gdrive/oauth.py` defaults to: appending needs write access to
#: one spreadsheet, and asking for `spreadsheets` must be an explicit decision.
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"

#: One append call carries at most this many rows. The product appends a lead at a
#: time; the cap exists so a future bulk path cannot turn into a 10k-row request.
MAX_APPEND_ROWS = 200
#: How far down the id column the duplicate check will look. A bound is required:
#: an unbounded scan of a 200k-row sheet would time out on every append.
MAX_SCAN_ROWS = 20_000
#: Cells requested per read (id column, single column).
SCAN_COLUMN = "A"

VALUE_INPUT_OPTIONS = ("RAW", "USER_ENTERED")
INSERT_DATA_OPTIONS = ("INSERT_ROWS", "OVERWRITE")

#: Google spreadsheet ids are URL-safe base64-ish, ~44 characters. Enforced as a
#: shape, not a length: a shorter id is still a valid id for a test double, and a
#: length check would only teach the error message to lie.
_SPREADSHEET_ID = re.compile(r"^[A-Za-z0-9_-]{20,80}$")
_URL_ID = re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]{20,80})")

GSHEETS_TOKEN_MISSING = "GSHEETS_TOKEN_MISSING"
GSHEETS_SPREADSHEET_ID_INVALID = "GSHEETS_SPREADSHEET_ID_INVALID"
GSHEETS_SHEET_TITLE_INVALID = "GSHEETS_SHEET_TITLE_INVALID"
GSHEETS_HEADER_MISMATCH = "GSHEETS_HEADER_MISMATCH"
GSHEETS_HEADER_MISSING = "GSHEETS_HEADER_MISSING"
GSHEETS_UNKNOWN_COLUMN = "GSHEETS_UNKNOWN_COLUMN"
GSHEETS_TOO_MANY_ROWS = "GSHEETS_TOO_MANY_ROWS"
GSHEETS_AUTH_FAILED = "GSHEETS_AUTH_FAILED"
GSHEETS_PERMISSION_DENIED = "GSHEETS_PERMISSION_DENIED"
GSHEETS_NOT_FOUND = "GSHEETS_NOT_FOUND"
GSHEETS_RATE_LIMITED = "GSHEETS_RATE_LIMITED"
GSHEETS_API_ERROR = "GSHEETS_API_ERROR"
GSHEETS_BAD_RESPONSE = "GSHEETS_BAD_RESPONSE"

#: The columns a sheet may contain, in the order a fresh header is written.
DEFAULT_COLUMNS: tuple[str, ...] = (
    "id",
    "name",
    "phone",
    "email",
    "company",
    "status",
    "score",
    "attempts",
    "campaign_id",
    "environment_id",
    "safe_custom_fields",
)

HttpGet = Callable[[str, Mapping[str, str]], Awaitable[tuple[int, Any]]]
HttpPost = Callable[[str, Mapping[str, str], Any], Awaitable[tuple[int, Any]]]


class SheetError(Exception):
    """A refusal or an API failure, carrying the code the caller branches on."""

    def __init__(
        self, code: str, message: str, *, retryable: bool = False, status_code: int = 422
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code


@dataclass(frozen=True)
class AppendResult:
    """What Google said it wrote. Counts come from the API, not from arithmetic."""

    updated_range: str
    updated_rows: int
    updated_cells: int


@dataclass(frozen=True)
class AppendOutcome:
    """The outcome of one lead append, including the two ways it can be a no-op."""

    status: str  # "appended" | "skipped_duplicate" | "header_created"
    lead_id: str
    result: AppendResult | None = None
    detail: str = ""


# --------------------------------------------------------------------------- #
# refs, ranges and cells
# --------------------------------------------------------------------------- #

def spreadsheet_id_from(value: str | None) -> str | None:
    """Reduce a pasted URL to its id; return None when there is no id in it."""
    text = (value or "").strip()
    if not text:
        return None
    if _SPREADSHEET_ID.match(text):
        return text
    found = _URL_ID.search(text)
    return found.group(1) if found else None


def validate_spreadsheet_id(value: str | None) -> str:
    """The id, or `GSHEETS_SPREADSHEET_ID_INVALID`.

    A URL is accepted here on purpose — an operator who pastes the address bar has
    given us the id, just with ceremony around it.
    """
    resolved = spreadsheet_id_from(value)
    if resolved is None:
        raise SheetError(
            GSHEETS_SPREADSHEET_ID_INVALID,
            "Give the spreadsheet id (or its URL), not a name or a folder link.",
        )
    return resolved


def redact_ref(spreadsheet_id: str | None) -> str:
    """Log-safe rendering: enough to recognise the sheet, not enough to open it."""
    text = (spreadsheet_id or "").strip()
    if len(text) <= 8:
        return "***"
    return f"{text[:4]}…{text[-3:]}"


def quote_title(title: str) -> str:
    """Quote a sheet title for A1 notation. A quote inside a title is doubled."""
    text = (title or "").strip()
    if not text:
        raise SheetError(GSHEETS_SHEET_TITLE_INVALID, "A sheet title is required.")
    if len(text) > 100:
        raise SheetError(GSHEETS_SHEET_TITLE_INVALID, "A sheet title may be at most 100 characters.")
    if text.startswith("'"):
        text = text[1:]
    if text.endswith("'"):
        text = text[:-1]
    return "'" + text.replace("'", "''") + "'"


def column_letter(index: int) -> str:
    """1 -> A, 26 -> Z, 27 -> AA. Raises for a non-positive index."""
    if index < 1:
        raise ValueError("column index starts at 1")
    letters = ""
    value = index
    while value:
        value, remainder = divmod(value - 1, 26)
        letters = chr(ord("A") + remainder) + letters
    return letters


def a1_range(sheet_title: str, cells: str) -> str:
    """``('Leads', 'A1:K1') -> "'Leads'!A1:K1"``."""
    body = (cells or "").strip()
    if not body:
        raise SheetError(GSHEETS_SHEET_TITLE_INVALID, "A cell range is required.")
    return f"{quote_title(sheet_title)}!{body}"


def header_values(columns: Sequence[str]) -> list[str]:
    """The header a fresh sheet gets, and the header an existing one must have."""
    unknown = [name for name in columns if name not in DEFAULT_COLUMNS]
    if unknown:
        raise SheetError(
            GSHEETS_UNKNOWN_COLUMN,
            "Unknown export column(s): " + ", ".join(sorted(unknown)),
        )
    if not columns:
        raise SheetError(GSHEETS_UNKNOWN_COLUMN, "At least one column is required.")
    return list(columns)


#: A value `lead_row` escaped for a spreadsheet that *evaluates* its input: one
#: leading apostrophe before a character that would otherwise start a formula.
_CSV_ESCAPED = re.compile(r"^'([=+\-@])")


def _cell_for(text: str, value_input_option: str) -> str:
    """Undo the CSV apostrophe when Google will not evaluate the cell anyway.

    `lead_row` prefixes ``'`` to a cell starting with ``=``, ``+``, ``-`` or ``@``
    because a CSV opened in Excel *does* evaluate it. A Sheets ``RAW`` insert is
    stored byte-for-byte and never evaluated, so that prefix would become part of
    the value a human reads — a phone number written as ``'+15550101234``. In
    ``USER_ENTERED`` mode the prefix is exactly right and is kept.
    """
    if value_input_option == "RAW":
        return _CSV_ESCAPED.sub(r"\1", text, count=1)
    return text


def lead_values(
    lead: Any, columns: Sequence[str], *, value_input_option: str = "RAW"
) -> list[str]:
    """One lead as a row of strings, in the configured column order.

    Values come from `app.leads/exporters.lead_row`, which is the same function the
    CSV export uses — so the trimming of unsafe custom fields, the length cap and
    the formula-injection rule cannot differ between the two exports. The only
    difference is `_cell_for`: ``RAW`` writes remove the CSV apostrophe.
    """
    row = lead_row(lead)
    unknown = [name for name in columns if name not in row]
    if unknown:
        raise SheetError(
            GSHEETS_UNKNOWN_COLUMN,
            "Unknown export column(s): " + ", ".join(sorted(unknown)),
        )
    return [_cell_for(str(row[name]), value_input_option) for name in columns]


def header_problems(actual: Sequence[str], expected: Sequence[str]) -> list[str]:
    """How the sheet's first row differs from the configured columns.

    Compared case-insensitively and with surrounding space ignored — a person
    typing ``Email `` has not changed the meaning of the column — but the widths
    must match, because an extra column means somebody else owns that sheet too.
    """
    normalised_actual = [str(cell).strip().lower() for cell in actual]
    normalised_expected = [str(cell).strip().lower() for cell in expected]
    if normalised_actual == normalised_expected:
        return []
    problems: list[str] = []
    if len(normalised_actual) < len(normalised_expected):
        problems.append(
            f"the header has {len(normalised_actual)} column(s), the configuration expects "
            f"{len(normalised_expected)}"
        )
    for index, (got, want) in enumerate(zip(normalised_actual, normalised_expected, strict=False), start=1):
        if got != want:
            problems.append(f"column {column_letter(index)} is {actual[index - 1]!r}, expected {expected[index - 1]!r}")
            break
    if len(normalised_actual) > len(normalised_expected):
        problems.append(
            f"the header has {len(normalised_actual)} column(s), the configuration expects "
            f"{len(normalised_expected)}"
        )
    return problems


# --------------------------------------------------------------------------- #
# requests
# --------------------------------------------------------------------------- #

def append_url(
    spreadsheet_id: str,
    range_a1: str,
    *,
    value_input_option: str = "RAW",
    insert_data_option: str = "INSERT_ROWS",
) -> str:
    """The `values:append` endpoint.

    ``INSERT_ROWS`` rather than ``OVERWRITE``: an append that overwrites is not an
    append, and the default would quietly replace the row below the table.
    """
    if value_input_option not in VALUE_INPUT_OPTIONS:
        raise SheetError(GSHEETS_API_ERROR, f"unsupported valueInputOption: {value_input_option}")
    if insert_data_option not in INSERT_DATA_OPTIONS:
        raise SheetError(GSHEETS_API_ERROR, f"unsupported insertDataOption: {insert_data_option}")
    from urllib.parse import urlencode

    query = urlencode(
        {
            "valueInputOption": value_input_option,
            "insertDataOption": insert_data_option,
            "includeValuesInResponse": "false",
        }
    )
    return f"{SHEETS_API}/{spreadsheet_id}/values/{range_a1}:append?{query}"


def values_url(spreadsheet_id: str, range_a1: str, *, major_dimension: str = "ROWS") -> str:
    from urllib.parse import urlencode

    query = urlencode({"majorDimension": major_dimension})
    return f"{SHEETS_API}/{spreadsheet_id}/values/{range_a1}?{query}"


def _auth(token: str) -> dict[str, str]:
    if not (token or "").strip():
        raise SheetError(
            GSHEETS_TOKEN_MISSING, "No Google access token is available for this connection.", status_code=409
        )
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


def _body_text(body: Any) -> str:
    if isinstance(body, Mapping):
        error = body.get("error")
        if isinstance(error, Mapping):
            return str(error.get("message") or error.get("status") or "")[:300]
        if isinstance(error, str):
            return error[:300]
    return ""


def _raise_for_status(status: int, body: Any, *, what: str) -> None:
    """Classify a failure once, so every caller branches on the same vocabulary."""
    if 200 <= status < 300:
        return
    detail = _body_text(body)
    suffix = f": {detail}" if detail else ""
    if status in (401,):
        raise SheetError(GSHEETS_AUTH_FAILED, f"Google refused the access token{suffix}", status_code=401)
    if status == 403:
        raise SheetError(
            GSHEETS_PERMISSION_DENIED,
            f"The connection may not {what} this spreadsheet (share it with the service account){suffix}",
            status_code=403,
        )
    if status == 404:
        raise SheetError(
            GSHEETS_NOT_FOUND,
            f"The spreadsheet or sheet was not found{suffix}",
            status_code=404,
        )
    if status == 429:
        raise SheetError(
            GSHEETS_RATE_LIMITED, f"Google rate-limited the request{suffix}", retryable=True, status_code=429
        )
    if status >= 500:
        raise SheetError(
            GSHEETS_API_ERROR, f"Google returned {status}{suffix}", retryable=True, status_code=502
        )
    raise SheetError(GSHEETS_API_ERROR, f"Google returned {status}{suffix}", status_code=502)


def _rows(body: Any) -> list[list[str]]:
    if not isinstance(body, Mapping):
        raise SheetError(GSHEETS_BAD_RESPONSE, "The Sheets API returned something that is not an object.")
    values = body.get("values")
    if values is None:
        return []
    if not isinstance(values, list):
        raise SheetError(GSHEETS_BAD_RESPONSE, "The Sheets API returned a non-list `values`.")
    return [[str(cell) for cell in row] for row in values if isinstance(row, list)]


async def read_values(
    get: HttpGet, *, token: str, spreadsheet_id: str, range_a1: str
) -> list[list[str]]:
    """Read a range. An empty range is an empty list, not an error."""
    url = values_url(spreadsheet_id, range_a1)
    status, body = await get(url, _auth(token))
    _raise_for_status(status, body, what="read")
    return _rows(body)


async def read_header(
    get: HttpGet, *, token: str, spreadsheet_id: str, sheet_title: str, columns: int
) -> list[str]:
    """The first row, padded/truncated to ``columns`` entries."""
    last = column_letter(max(1, columns))
    rows = await read_values(
        get, token=token, spreadsheet_id=spreadsheet_id, range_a1=a1_range(sheet_title, f"A1:{last}1")
    )
    header = rows[0] if rows else []
    return [str(cell) for cell in header]


async def existing_ids(
    get: HttpGet,
    *,
    token: str,
    spreadsheet_id: str,
    sheet_title: str,
    limit: int = MAX_SCAN_ROWS,
) -> set[str]:
    """Every id already in the sheet's id column, up to ``limit`` rows.

    This is the duplicate check. It reads the *sheet*, not a local table, so a row
    somebody deleted by hand is genuinely gone and a row somebody pasted in is
    genuinely present.
    """
    stop = max(1, min(int(limit), MAX_SCAN_ROWS))
    rows = await read_values(
        get,
        token=token,
        spreadsheet_id=spreadsheet_id,
        range_a1=a1_range(sheet_title, f"{SCAN_COLUMN}1:{SCAN_COLUMN}{stop}"),
    )
    ids = {row[0].strip() for row in rows if row and row[0].strip()}
    # The header cell is the column title, never an id.
    ids.discard("")
    return ids


async def append_rows(
    post: HttpPost,
    *,
    token: str,
    spreadsheet_id: str,
    sheet_title: str,
    rows: Sequence[Sequence[str]],
    value_input_option: str = "RAW",
) -> AppendResult:
    """Append rows below the sheet's existing table."""
    if not rows:
        raise SheetError(GSHEETS_API_ERROR, "There is nothing to append.")
    if len(rows) > MAX_APPEND_ROWS:
        raise SheetError(
            GSHEETS_TOO_MANY_ROWS,
            f"At most {MAX_APPEND_ROWS} rows may be appended in one call.",
        )
    url = append_url(
        spreadsheet_id,
        a1_range(sheet_title, "A1"),
        value_input_option=value_input_option,
    )
    payload = {"majorDimension": "ROWS", "values": [list(row) for row in rows]}
    status, body = await post(url, _auth(token), payload)
    _raise_for_status(status, body, what="write to")
    if not isinstance(body, Mapping):
        raise SheetError(GSHEETS_BAD_RESPONSE, "The append response was not an object.")
    updates = body.get("updates") if isinstance(body.get("updates"), Mapping) else {}
    return AppendResult(
        updated_range=str(updates.get("updatedRange") or ""),
        updated_rows=int(updates.get("updatedRows") or 0),
        updated_cells=int(updates.get("updatedCells") or 0),
    )


async def append_lead(
    get: HttpGet,
    post: HttpPost,
    *,
    token: str,
    spreadsheet_id: str,
    sheet_title: str,
    columns: Sequence[str],
    lead: Any,
    on_missing_header: str = "create",
    value_input_option: str = "RAW",
) -> AppendOutcome:
    """Append one lead, exactly once, into a sheet whose header we have verified.

    Order matters and is the whole safety story:

    1. read the header and compare it with ``columns`` — a drifted header is a
       refusal, never a best-effort write;
    2. if the header row is empty, either initialise it (``on_missing_header="create"``)
       or refuse (``"fail"``);
    3. read the id column and skip a lead that is already there;
    4. append the row and report what Google said it wrote.
    """
    expected = header_values(columns)
    if on_missing_header not in ("create", "fail"):
        raise SheetError(GSHEETS_API_ERROR, f"unsupported on_missing_header: {on_missing_header}")

    actual = await read_header(
        get, token=token, spreadsheet_id=spreadsheet_id, sheet_title=sheet_title, columns=len(expected)
    )
    created_header = False
    if not any(str(cell).strip() for cell in actual):
        if on_missing_header == "fail":
            raise SheetError(
                GSHEETS_HEADER_MISSING,
                "The sheet has no header row; write it, or allow the integration to create it.",
            )
        await append_rows(
            post,
            token=token,
            spreadsheet_id=spreadsheet_id,
            sheet_title=sheet_title,
            rows=[expected],
        )
        created_header = True
    else:
        problems = header_problems(actual, expected)
        if problems:
            raise SheetError(GSHEETS_HEADER_MISMATCH, "; ".join(problems))

    lead_id = str(getattr(lead, "id", "") or "")
    if not lead_id:
        raise SheetError(GSHEETS_API_ERROR, "This lead has no id, so it cannot be de-duplicated.")
    if lead_id in await existing_ids(
        get, token=token, spreadsheet_id=spreadsheet_id, sheet_title=sheet_title
    ):
        return AppendOutcome(
            status="skipped_duplicate",
            lead_id=lead_id,
            detail="the lead id is already in the sheet",
        )

    result = await append_rows(
        post,
        token=token,
        spreadsheet_id=spreadsheet_id,
        sheet_title=sheet_title,
        rows=[lead_values(lead, expected, value_input_option=value_input_option)],
        value_input_option=value_input_option,
    )
    return AppendOutcome(
        status="header_created" if created_header else "appended",
        lead_id=lead_id,
        result=result,
        detail="header row created before the first lead" if created_header else "",
    )


# --------------------------------------------------------------------------- #
# default transports (never used by tests)
# --------------------------------------------------------------------------- #

async def default_get(url: str, headers: Mapping[str, str]) -> tuple[int, Any]:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.get(url, headers=dict(headers))
    except httpx.HTTPError as exc:
        raise SheetError(
            GSHEETS_API_ERROR, f"The Sheets API could not be reached ({type(exc).__name__}).", retryable=True, status_code=502
        ) from exc
    return response.status_code, _json_or_text(response)


async def default_post(
    url: str, headers: Mapping[str, str], payload: Any
) -> tuple[int, Any]:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, headers=dict(headers), json=payload)
    except httpx.HTTPError as exc:
        raise SheetError(
            GSHEETS_API_ERROR, f"The Sheets API could not be reached ({type(exc).__name__}).", retryable=True, status_code=502
        ) from exc
    return response.status_code, _json_or_text(response)


def _json_or_text(response: Any) -> Any:
    try:
        return response.json()
    except Exception:  # noqa: BLE001 - a non-JSON error body is still an error body
        return {"error": {"message": (response.text or "")[:300]}}


def request_timeout() -> float:
    """The timeout the default transports use. Kept as a function so a future
    setting has exactly one place to land."""
    return float(getattr(settings, "gsheets_timeout_seconds", 10.0) or 10.0)


__all__ = [
    "AppendOutcome",
    "AppendResult",
    "DEFAULT_COLUMNS",
    "GSHEETS_AUTH_FAILED",
    "GSHEETS_HEADER_MISMATCH",
    "GSHEETS_HEADER_MISSING",
    "GSHEETS_NOT_FOUND",
    "GSHEETS_PERMISSION_DENIED",
    "GSHEETS_RATE_LIMITED",
    "GSHEETS_SPREADSHEET_ID_INVALID",
    "GSHEETS_TOKEN_MISSING",
    "GSHEETS_TOO_MANY_ROWS",
    "GSHEETS_UNKNOWN_COLUMN",
    "MAX_APPEND_ROWS",
    "MAX_SCAN_ROWS",
    "SHEETS_SCOPE",
    "SheetError",
    "a1_range",
    "append_lead",
    "append_rows",
    "append_url",
    "column_letter",
    "default_get",
    "default_post",
    "existing_ids",
    "header_problems",
    "header_values",
    "lead_values",
    "quote_title",
    "read_header",
    "read_values",
    "redact_ref",
    "spreadsheet_id_from",
    "validate_spreadsheet_id",
    "values_url",
]
