"""F11 — appending a lead to a Google Sheet, exactly once.

Every test here runs against `FakeSheets`, an in-memory stand-in for the Sheets
API that keeps a header row, a list of rows, and a request log. **No test has ever
contacted Google**, and none needs a Google account: the transport is injected in
the client, and the one credential path that is exercised uses the repository's own
AES-GCM envelope with the development key ring.

The properties worth naming, because each is a way to corrupt somebody's document:

* a header that no longer matches the configuration is a **refusal**, not a
  best-effort write into whatever column happens to be third;
* a lead already in the sheet is a **skip**, so a retried batch does not duplicate
  rows in a sheet a human is reading;
* a cell beginning with `=`, `+`, `-` or `@` is neutralised, because Google
  evaluates it — the same rule the CSV export already applies;
* the spreadsheet id is validated (and a pasted URL reduced) *before* a request is
  made, so a typo is a 422 rather than a 404 from Google;
* and `status()` never returns the token or the full spreadsheet id.
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Mapping

import pytest
from sqlalchemy import select
from app.db.integrations_v2_models import IntegrationConnection
from app.integrations import gsheets
from app.integrations.gsheets import SheetError
from app.integrations_v2.core.connection_store import seal_secret_bundle
from app.services import gsheets_export_service as service
from tests.conftest import auth_headers, make_lead, make_tenant, make_user

SHEET = "Leads"
COLUMNS = list(gsheets.DEFAULT_COLUMNS)
TOKEN = "ya29.test-token"
SPREADSHEET = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"


class FakeSheets:
    """A sheet with a header, rows, and a log of what was asked of it."""

    def __init__(
        self,
        *,
        header: list[str] | None = None,
        rows: list[list[str]] | None = None,
        fail_status: int = 0,
        fail_body: Any = None,
    ) -> None:
        self.header = list(header if header is not None else COLUMNS)
        self.rows = [list(row) for row in (rows or [])]
        self.fail_status = fail_status
        self.fail_body = fail_body or {"error": {"message": "boom"}}
        self.calls: list[tuple[str, str]] = []

    # -- the two injected transports ----------------------------------------

    async def get(self, url: str, headers: Mapping[str, str]) -> tuple[int, Any]:
        self.calls.append(("GET", url))
        assert headers.get("Authorization") == f"Bearer {TOKEN}"
        if self.fail_status:
            return self.fail_status, self.fail_body
        sheet_range = _range_of(url)
        if re.fullmatch(r"A1:[A-Z]+1", sheet_range):
            return 200, {"values": [self.header] if any(self.header) else []}
        if re.fullmatch(r"A1:A\d+", sheet_range):
            body = [self.header[:1]] if any(self.header) else []
            body += [[row[0]] if row else [""] for row in self.rows]
            return 200, {"values": body}
        raise AssertionError(f"unexpected range {sheet_range!r}")

    async def post(
        self, url: str, headers: Mapping[str, str], payload: Any
    ) -> tuple[int, Any]:
        self.calls.append(("POST", url))
        assert headers.get("Authorization") == f"Bearer {TOKEN}"
        if self.fail_status:
            return self.fail_status, self.fail_body
        values = payload["values"]
        if not any(self.header):
            self.header = list(values[0])
            appended = values[1:]
        else:
            appended = values
        self.rows.extend(list(row) for row in appended)
        return 200, {
            "updates": {
                "updatedRange": f"{SHEET}!A{len(self.rows)}",
                "updatedRows": len(values) if appended or not appended else len(values),
                "updatedCells": sum(len(row) for row in values),
            }
        }


def _range_of(url: str) -> str:
    """The A1 part of a `values/<range>` URL, with the quoted sheet prefix removed."""
    match = re.search(r"/values/(.+?)(?::append)?\?", url)
    assert match, url
    return match.group(1).split("!", 1)[-1]


# --------------------------------------------------------------------------- #
# refs, ranges, cells
# --------------------------------------------------------------------------- #

def test_a_bare_spreadsheet_id_is_accepted():
    assert gsheets.validate_spreadsheet_id(SPREADSHEET) == SPREADSHEET


def test_a_pasted_google_url_is_reduced_to_its_id():
    url = f"https://docs.google.com/spreadsheets/d/{SPREADSHEET}/edit#gid=0"
    assert gsheets.spreadsheet_id_from(url) == SPREADSHEET
    assert gsheets.validate_spreadsheet_id(url) == SPREADSHEET


@pytest.mark.parametrize("bad", ["", "   ", "Leads 2026", "folder/abc", "https://drive.google.com/drive/folders/x"])
def test_something_that_is_not_an_id_or_a_sheet_url_is_refused(bad):
    with pytest.raises(SheetError) as excinfo:
        gsheets.validate_spreadsheet_id(bad)
    assert excinfo.value.code == gsheets.GSHEETS_SPREADSHEET_ID_INVALID


def test_the_redacted_ref_keeps_the_ends_and_hides_the_middle():
    redacted = gsheets.redact_ref(SPREADSHEET)
    assert redacted.startswith(SPREADSHEET[:4]) and redacted.endswith(SPREADSHEET[-3:])
    assert SPREADSHEET[10:20] not in redacted


def test_a_title_with_an_apostrophe_is_quoted_correctly():
    assert gsheets.quote_title("Q1 Leads") == "'Q1 Leads'"
    assert gsheets.quote_title("Bob's leads") == "'Bob''s leads'"


@pytest.mark.parametrize("bad", ["", "   "])
def test_an_empty_title_is_refused(bad):
    with pytest.raises(SheetError) as excinfo:
        gsheets.quote_title(bad)
    assert excinfo.value.code == gsheets.GSHEETS_SHEET_TITLE_INVALID


def test_an_a1_range_is_quoted_and_namespaced():
    assert gsheets.a1_range("Leads", "A1:K1") == "'Leads'!A1:K1"


@pytest.mark.parametrize(
    ("index", "letter"), [(1, "A"), (26, "Z"), (27, "AA"), (52, "AZ"), (702, "ZZ"), (703, "AAA")]
)
def test_column_letters_wrap_like_a_spreadsheet(index, letter):
    assert gsheets.column_letter(index) == letter


def test_an_unknown_column_is_refused_rather_than_written_as_a_blank():
    with pytest.raises(SheetError) as excinfo:
        gsheets.header_values(["id", "phone_nubmer"])
    assert excinfo.value.code == gsheets.GSHEETS_UNKNOWN_COLUMN
    assert "phone_nubmer" in excinfo.value.message


def test_header_problems_is_silent_when_the_columns_match_ignoring_case_and_space():
    assert gsheets.header_problems([" ID", "Name ", "PHONE"], ["id", "name", "phone"]) == []


def test_a_reordered_header_names_the_first_column_that_differs():
    problems = gsheets.header_problems(["id", "email", "phone"], ["id", "phone", "email"])
    assert problems and "column B" in problems[0]


def test_a_wider_header_is_reported_as_a_width_mismatch():
    problems = gsheets.header_problems(COLUMNS + ["notes"], COLUMNS)
    assert any("column(s)" in problem for problem in problems)


# --------------------------------------------------------------------------- #
# building a row
# --------------------------------------------------------------------------- #

def test_a_lead_row_follows_the_configured_column_order():
    lead = _lead_stub()
    values = gsheets.lead_values(lead, ["id", "phone", "name"])
    # RAW inserts are never evaluated, so the number is written as a number.
    assert values == [str(lead.id), "+15551234567", "Jane Doe"]


def test_a_user_entered_insert_keeps_the_apostrophe_that_stops_evaluation():
    lead = _lead_stub()
    assert gsheets.lead_values(lead, ["phone"], value_input_option="USER_ENTERED") == [
        "'+15551234567"
    ]


def test_a_formula_shaped_cell_is_neutralised_when_google_would_evaluate_it():
    lead = _lead_stub(name="=HYPERLINK(\"http://evil\",\"click\")")
    assert gsheets.lead_values(lead, ["name"], value_input_option="USER_ENTERED")[0].startswith("'=")


def test_a_raw_insert_needs_no_apostrophe_because_nothing_is_evaluated():
    lead = _lead_stub(name="=HYPERLINK(\"http://evil\",\"click\")")
    assert gsheets.lead_values(lead, ["name"])[0] == "=HYPERLINK(\"http://evil\",\"click\")"


def test_a_lead_with_a_column_outside_the_vocabulary_is_refused():
    with pytest.raises(SheetError) as excinfo:
        gsheets.lead_values(_lead_stub(), ["id", "totally_new_column"])
    assert excinfo.value.code == gsheets.GSHEETS_UNKNOWN_COLUMN


# --------------------------------------------------------------------------- #
# request shape
# --------------------------------------------------------------------------- #

def test_append_requests_insert_rows_and_raw_values():
    url = gsheets.append_url(SPREADSHEET, "'Leads'!A1")
    assert url.endswith(":append?valueInputOption=RAW&insertDataOption=INSERT_ROWS&includeValuesInResponse=false")
    # OVERWRITE would replace the row below the table instead of adding to it.
    assert "OVERWRITE" not in url


async def test_a_missing_token_is_refused_before_any_request_is_made():
    fake = FakeSheets()
    with pytest.raises(SheetError) as excinfo:
        await gsheets.append_rows(
            fake.post, token="", spreadsheet_id=SPREADSHEET, sheet_title=SHEET, rows=[["x"]]
        )
    assert excinfo.value.code == gsheets.GSHEETS_TOKEN_MISSING
    assert fake.calls == []


@pytest.mark.parametrize(
    ("status", "code", "retryable"),
    [
        (401, gsheets.GSHEETS_AUTH_FAILED, False),
        (403, gsheets.GSHEETS_PERMISSION_DENIED, False),
        (404, gsheets.GSHEETS_NOT_FOUND, False),
        (429, gsheets.GSHEETS_RATE_LIMITED, True),
        (500, gsheets.GSHEETS_API_ERROR, True),
    ],
)
async def test_api_failures_are_classified_once(status, code, retryable):
    fake = FakeSheets(fail_status=status)
    with pytest.raises(SheetError) as excinfo:
        await gsheets.append_rows(
            fake.post, token=TOKEN, spreadsheet_id=SPREADSHEET, sheet_title=SHEET, rows=[["x"]]
        )
    assert excinfo.value.code == code
    assert excinfo.value.retryable is retryable


async def test_too_many_rows_in_one_call_is_refused():
    fake = FakeSheets()
    with pytest.raises(SheetError) as excinfo:
        await gsheets.append_rows(
            fake.post,
            token=TOKEN,
            spreadsheet_id=SPREADSHEET,
            sheet_title=SHEET,
            rows=[["x"]] * (gsheets.MAX_APPEND_ROWS + 1),
        )
    assert excinfo.value.code == gsheets.GSHEETS_TOO_MANY_ROWS


async def test_reading_an_empty_sheet_returns_an_empty_header():
    fake = FakeSheets(header=[])
    header = await gsheets.read_header(
        fake.get, token=TOKEN, spreadsheet_id=SPREADSHEET, sheet_title=SHEET, columns=len(COLUMNS)
    )
    assert header == []


# --------------------------------------------------------------------------- #
# append_lead: the safety story
# --------------------------------------------------------------------------- #

async def test_a_lead_is_appended_and_the_counts_come_from_the_api():
    fake = FakeSheets()
    outcome = await gsheets.append_lead(
        fake.get,
        fake.post,
        token=TOKEN,
        spreadsheet_id=SPREADSHEET,
        sheet_title=SHEET,
        columns=COLUMNS,
        lead=_lead_stub(),
    )

    assert outcome.status == "appended"
    assert outcome.result is not None and outcome.result.updated_cells == len(COLUMNS)
    assert len(fake.rows) == 1
    assert fake.rows[0][0] == str(outcome.lead_id)


async def test_a_lead_already_in_the_sheet_is_skipped_not_appended_again():
    lead = _lead_stub()
    fake = FakeSheets(rows=[[str(lead.id)] + [""] * (len(COLUMNS) - 1)])

    outcome = await gsheets.append_lead(
        fake.get,
        fake.post,
        token=TOKEN,
        spreadsheet_id=SPREADSHEET,
        sheet_title=SHEET,
        columns=COLUMNS,
        lead=lead,
    )

    assert outcome.status == "skipped_duplicate"
    assert [method for method, _ in fake.calls] == ["GET", "GET"]      # header + id column
    assert len(fake.rows) == 1


async def test_a_drifted_header_is_refused_and_no_row_is_written():
    fake = FakeSheets(header=["id", "email", "phone"] + COLUMNS[3:])

    with pytest.raises(SheetError) as excinfo:
        await gsheets.append_lead(
            fake.get,
            fake.post,
            token=TOKEN,
            spreadsheet_id=SPREADSHEET,
            sheet_title=SHEET,
            columns=COLUMNS,
            lead=_lead_stub(),
        )

    assert excinfo.value.code == gsheets.GSHEETS_HEADER_MISMATCH
    assert "POST" not in [method for method, _ in fake.calls]
    assert fake.rows == []


async def test_an_empty_sheet_gets_its_header_written_first():
    fake = FakeSheets(header=[])

    outcome = await gsheets.append_lead(
        fake.get,
        fake.post,
        token=TOKEN,
        spreadsheet_id=SPREADSHEET,
        sheet_title=SHEET,
        columns=COLUMNS,
        lead=_lead_stub(),
    )

    assert outcome.status == "header_created"
    assert fake.header == COLUMNS
    assert len(fake.rows) == 1


async def test_a_missing_header_can_be_a_refusal_instead():
    fake = FakeSheets(header=[])

    with pytest.raises(SheetError) as excinfo:
        await gsheets.append_lead(
            fake.get,
            fake.post,
            token=TOKEN,
            spreadsheet_id=SPREADSHEET,
            sheet_title=SHEET,
            columns=COLUMNS,
            lead=_lead_stub(),
            on_missing_header="fail",
        )

    assert excinfo.value.code == gsheets.GSHEETS_HEADER_MISSING
    assert fake.rows == []


async def test_a_lead_without_an_id_cannot_be_deduplicated_and_is_refused():
    fake = FakeSheets()
    lead = _lead_stub()
    lead.id = None

    with pytest.raises(SheetError):
        await gsheets.append_lead(
            fake.get,
            fake.post,
            token=TOKEN,
            spreadsheet_id=SPREADSHEET,
            sheet_title=SHEET,
            columns=COLUMNS,
            lead=lead,
        )


# --------------------------------------------------------------------------- #
# the service: connection, credentials, health
# --------------------------------------------------------------------------- #

def _lead_stub(**overrides):
    from types import SimpleNamespace

    fields = {
        "id": uuid.uuid4(),
        "name": "Jane Doe",
        "phone": "+15551234567",
        "email": "jane@example.com",
        "company": "Doe Plumbing",
        "status": "new",
        "score": 42,
        "attempts": 1,
        "campaign_id": None,
        "environment_id": None,
        "custom_fields": {"source": "sheet"},
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


async def _connection(
    db, tenant, *, status: str = "active", token: str = TOKEN, config: dict | None = None
) -> IntegrationConnection:
    row = IntegrationConnection(
        tenant_id=tenant.id,
        environment_id=None,
        provider=service.PROVIDER,
        category=service.CATEGORY,
        display_name="Leads sheet",
        auth_kind="oauth2",
        status=status,
        external_account_id="default",
        scopes=[gsheets.SHEETS_SCOPE],
        config_json=config if config is not None else {
            "spreadsheet_id": SPREADSHEET,
            "sheet_title": SHEET,
            "columns": COLUMNS,
        },
    )
    if token:
        envelope, key_id = seal_secret_bundle(
            {"access_token": token}, tenant_id=tenant.id, provider=service.PROVIDER
        )
        row.token_secret_ref = envelope
        row.encryption_key_id = key_id
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def test_no_connection_is_a_409_that_says_what_to_do(db):
    tenant = await make_tenant(db, "No Sheets Clinic")
    with pytest.raises(SheetError) as excinfo:
        await service.resolve_connection(db, tenant.id)

    assert excinfo.value.code == service.GSHEETS_NOT_CONNECTED
    assert excinfo.value.status_code == 409


async def test_a_revoked_connection_is_not_used(db):
    tenant = await make_tenant(db, "Revoked Clinic")
    await _connection(db, tenant, status="revoked")

    with pytest.raises(SheetError) as excinfo:
        await service.resolve_connection(db, tenant.id)
    assert excinfo.value.code == service.GSHEETS_NOT_CONNECTED


async def test_a_config_without_a_spreadsheet_id_is_invalid(db):
    tenant = await make_tenant(db, "Config Clinic")
    row = await _connection(db, tenant, config={"sheet_title": SHEET})

    with pytest.raises(SheetError) as excinfo:
        service.sheet_target(row)
    assert excinfo.value.code == service.GSHEETS_CONFIG_INVALID


async def test_a_config_naming_an_unknown_column_is_invalid(db):
    tenant = await make_tenant(db, "Columns Clinic")
    row = await _connection(db, tenant, config={"spreadsheet_id": SPREADSHEET, "columns": ["id", "nope"]})

    with pytest.raises(SheetError) as excinfo:
        service.sheet_target(row)
    assert excinfo.value.code == service.GSHEETS_CONFIG_INVALID


async def test_a_connection_without_a_stored_token_is_a_409_not_a_retry(db):
    tenant = await make_tenant(db, "Tokenless Clinic")
    row = await _connection(db, tenant, token="")

    with pytest.raises(SheetError) as excinfo:
        service.access_token(row)
    assert excinfo.value.code == gsheets.GSHEETS_TOKEN_MISSING


async def test_the_stored_token_is_decrypted_for_this_tenant_and_provider(db):
    tenant = await make_tenant(db, "Crypto Clinic")
    row = await _connection(db, tenant, token="ya29.sealed")

    assert service.access_token(row) == "ya29.sealed"


async def test_the_service_appends_and_records_a_healthy_connection(db, monkeypatch):
    tenant = await make_tenant(db, "Healthy Clinic")
    row = await _connection(db, tenant)
    fake = FakeSheets()
    monkeypatch.setattr(gsheets, "default_get", fake.get)
    monkeypatch.setattr(gsheets, "default_post", fake.post)

    outcome = await service.append_lead(db, tenant_id=tenant.id, lead=_lead_stub())
    await db.commit()
    await db.refresh(row)

    assert outcome["status"] == "appended"
    assert row.last_health_ok is True
    assert row.last_error == ""


async def test_a_failure_is_recorded_with_a_code_and_never_a_response_body(db, monkeypatch):
    tenant = await make_tenant(db, "Unhealthy Clinic")
    row = await _connection(db, tenant)
    fake = FakeSheets(fail_status=403, fail_body={"error": {"message": f"no access to {SPREADSHEET}"}})
    monkeypatch.setattr(gsheets, "default_get", fake.get)
    monkeypatch.setattr(gsheets, "default_post", fake.post)

    with pytest.raises(SheetError):
        await service.append_lead(db, tenant_id=tenant.id, lead=_lead_stub())
    await db.commit()
    await db.refresh(row)

    assert row.last_health_ok is False
    # The code, not the provider's prose: the prose quoted the spreadsheet id.
    assert row.last_error == gsheets.GSHEETS_PERMISSION_DENIED
    assert SPREADSHEET not in row.last_error


# --------------------------------------------------------------------------- #
# the API
# --------------------------------------------------------------------------- #

async def _owner(client, db, tenant):
    from app.db.models import UserRole

    user = await make_user(db, tenant, UserRole.OWNER)
    return await auth_headers(client, user)


async def test_status_says_not_connected_when_there_is_no_connection(client, db):
    tenant = await make_tenant(db, "Status Clinic")
    headers = await _owner(client, db, tenant)

    resp = await client.get("/api/integrations/gsheets/status", headers=headers)

    assert resp.status_code == 200, resp.text
    assert resp.json()["connected"] is False
    assert resp.json()["has_credentials"] is False


async def test_status_never_returns_the_token_or_the_full_spreadsheet_id(client, db):
    tenant = await make_tenant(db, "Status Secret Clinic")
    await _connection(db, tenant)
    headers = await _owner(client, db, tenant)

    resp = await client.get("/api/integrations/gsheets/status", headers=headers)

    body = resp.text
    assert resp.json()["connected"] is True
    assert TOKEN not in body
    assert SPREADSHEET not in body
    assert gsheets.redact_ref(SPREADSHEET) in body


async def test_appending_requires_a_token(client):
    resp = await client.post("/api/integrations/gsheets/append", json={"lead_ids": [str(uuid.uuid4())]})
    assert resp.status_code in (401, 403)


async def test_appending_without_a_connection_is_a_409(client, db):
    tenant = await make_tenant(db, "Append Off Clinic")
    lead = await make_lead(db, tenant)
    headers = await _owner(client, db, tenant)

    resp = await client.post(
        "/api/integrations/gsheets/append", json={"lead_ids": [str(lead.id)]}, headers=headers
    )

    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == service.GSHEETS_NOT_CONNECTED


async def test_appending_through_the_api_writes_one_row(client, db, monkeypatch):
    tenant = await make_tenant(db, "Append On Clinic")
    lead = await make_lead(db, tenant, phone="+15551234567", name="Jane Doe")
    await _connection(db, tenant)
    fake = FakeSheets()
    monkeypatch.setattr(gsheets, "default_get", fake.get)
    monkeypatch.setattr(gsheets, "default_post", fake.post)
    headers = await _owner(client, db, tenant)

    resp = await client.post(
        "/api/integrations/gsheets/append", json={"lead_ids": [str(lead.id)]}, headers=headers
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["appended"], body["skipped"], body["failed"]) == (1, 0, 0)
    assert body["results"][0]["status"] == "appended"
    assert len(fake.rows) == 1 and fake.rows[0][0] == str(lead.id)


async def test_a_second_append_of_the_same_lead_is_reported_as_a_skip(client, db, monkeypatch):
    tenant = await make_tenant(db, "Append Twice Clinic")
    lead = await make_lead(db, tenant)
    await _connection(db, tenant)
    fake = FakeSheets()
    monkeypatch.setattr(gsheets, "default_get", fake.get)
    monkeypatch.setattr(gsheets, "default_post", fake.post)
    headers = await _owner(client, db, tenant)

    await client.post("/api/integrations/gsheets/append", json={"lead_ids": [str(lead.id)]}, headers=headers)
    second = await client.post(
        "/api/integrations/gsheets/append", json={"lead_ids": [str(lead.id)]}, headers=headers
    )

    assert second.json()["skipped"] == 1
    assert len(fake.rows) == 1


async def test_another_tenants_lead_is_not_appendable(client, db, monkeypatch):
    mine = await make_tenant(db, "Sheet Mine")
    theirs = await make_tenant(db, "Sheet Theirs")
    their_lead = await make_lead(db, theirs)
    await _connection(db, mine)
    fake = FakeSheets()
    monkeypatch.setattr(gsheets, "default_get", fake.get)
    monkeypatch.setattr(gsheets, "default_post", fake.post)
    headers = await _owner(client, db, mine)

    resp = await client.post(
        "/api/integrations/gsheets/append", json={"lead_ids": [str(their_lead.id)]}, headers=headers
    )

    body = resp.json()
    assert body["failed"] == 1
    assert body["results"][0]["code"] == "LEAD_NOT_FOUND"
    assert fake.rows == []


async def test_a_rejected_batch_entry_does_not_stop_the_others(client, db, monkeypatch):
    tenant = await make_tenant(db, "Mixed Batch Clinic")
    good = await make_lead(db, tenant)
    await _connection(db, tenant)
    fake = FakeSheets()
    monkeypatch.setattr(gsheets, "default_get", fake.get)
    monkeypatch.setattr(gsheets, "default_post", fake.post)
    headers = await _owner(client, db, tenant)

    resp = await client.post(
        "/api/integrations/gsheets/append",
        json={"lead_ids": [str(uuid.uuid4()), str(good.id)]},
        headers=headers,
    )

    body = resp.json()
    assert (body["appended"], body["failed"]) == (1, 1)
    assert len(fake.rows) == 1


# --------------------------------------------------------------------------- #
# the automatic path: lead captured → job queued → row appended
# --------------------------------------------------------------------------- #

async def _jobs_for(db, tenant, job_type: str = "sheets.append_lead"):
    from app.db.models import DurableJob

    return (
        await db.execute(
            select(DurableJob).where(
                DurableJob.tenant_id == tenant.id, DurableJob.job_type == job_type
            )
        )
    ).scalars().all()


async def test_capturing_a_lead_queues_one_append_when_a_sheet_is_configured(db):
    from app.leads import service as lead_service

    tenant = await make_tenant(db, "Auto Capture Clinic")
    await _connection(db, tenant)

    lead, created = await lead_service.create_lead(
        db, tenant_id=tenant.id, phone="+15550001111", name="Ada"
    )
    await db.commit()

    jobs = await _jobs_for(db, tenant)
    assert created is True
    assert len(jobs) == 1
    assert jobs[0].payload == {"lead_id": str(lead.id)}


async def test_a_tenant_without_a_sheet_gets_no_job_at_all(db):
    from app.leads import service as lead_service

    tenant = await make_tenant(db, "Auto Silent Clinic")
    await lead_service.create_lead(db, tenant_id=tenant.id, phone="+15550002222")
    await db.commit()

    assert await _jobs_for(db, tenant) == []


async def test_queuing_the_same_lead_twice_yields_one_job(db):
    from app.integrations import gsheets_jobs

    tenant = await make_tenant(db, "Auto Once Clinic")
    await _connection(db, tenant)
    lead = await make_lead(db, tenant)

    first = await gsheets_jobs.enqueue_lead_append(db, lead)
    second = await gsheets_jobs.enqueue_lead_append(db, lead)
    await db.commit()

    assert (first, second) == (True, False)
    assert len(await _jobs_for(db, tenant)) == 1


async def test_the_handler_appends_the_lead_the_job_names(db, sessionmaker_, monkeypatch):
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: sessionmaker_)
    from app.integrations import gsheets_jobs

    tenant = await make_tenant(db, "Auto Handler Clinic")
    lead = await make_lead(db, tenant)
    await _connection(db, tenant)
    fake = FakeSheets()
    monkeypatch.setattr(gsheets, "default_get", fake.get)
    monkeypatch.setattr(gsheets, "default_post", fake.post)

    job = _job_stub(tenant.id, {"lead_id": str(lead.id)})
    result = await gsheets_jobs.handle_sheets_append(job)

    assert result["status"] == "appended"
    assert len(fake.rows) == 1


async def test_the_handler_skips_a_lead_the_sheet_already_has(db, sessionmaker_, monkeypatch):
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: sessionmaker_)
    from app.integrations import gsheets_jobs

    tenant = await make_tenant(db, "Auto Duplicate Clinic")
    lead = await make_lead(db, tenant)
    await _connection(db, tenant)
    fake = FakeSheets(rows=[[str(lead.id)] + [""] * (len(COLUMNS) - 1)])
    monkeypatch.setattr(gsheets, "default_get", fake.get)
    monkeypatch.setattr(gsheets, "default_post", fake.post)

    result = await gsheets_jobs.handle_sheets_append(
        _job_stub(tenant.id, {"lead_id": str(lead.id)})
    )

    assert result["status"] == "skipped_duplicate"
    assert len(fake.rows) == 1


async def test_the_handler_is_done_when_the_connection_was_removed_meanwhile(db, sessionmaker_, monkeypatch):
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: sessionmaker_)
    from app.integrations import gsheets_jobs

    tenant = await make_tenant(db, "Auto Gone Clinic")
    lead = await make_lead(db, tenant)

    result = await gsheets_jobs.handle_sheets_append(
        _job_stub(tenant.id, {"lead_id": str(lead.id)})
    )

    assert result["status"] == "not_connected"


async def test_a_deleted_lead_is_a_permanent_failure_not_a_retry(db, sessionmaker_, monkeypatch):
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: sessionmaker_)
    from app.integrations import gsheets_jobs
    from app.jobs.models import PermanentJobError

    tenant = await make_tenant(db, "Auto Deleted Clinic")
    await _connection(db, tenant)

    with pytest.raises(PermanentJobError):
        await gsheets_jobs.handle_sheets_append(
            _job_stub(tenant.id, {"lead_id": str(uuid.uuid4())})
        )


async def test_a_drifted_header_is_not_retried(db, sessionmaker_, monkeypatch):
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: sessionmaker_)
    from app.integrations import gsheets_jobs
    from app.jobs.models import PermanentJobError

    tenant = await make_tenant(db, "Auto Drift Clinic")
    lead = await make_lead(db, tenant)
    await _connection(db, tenant)
    fake = FakeSheets(header=["id", "email", "phone"] + COLUMNS[3:])
    monkeypatch.setattr(gsheets, "default_get", fake.get)
    monkeypatch.setattr(gsheets, "default_post", fake.post)

    with pytest.raises(PermanentJobError):
        await gsheets_jobs.handle_sheets_append(_job_stub(tenant.id, {"lead_id": str(lead.id)}))


async def test_a_rate_limit_is_raised_so_the_worker_retries_it(db, sessionmaker_, monkeypatch):
    monkeypatch.setattr("app.db.session.get_sessionmaker", lambda: sessionmaker_)
    from app.integrations import gsheets_jobs
    from app.integrations.gsheets import SheetError

    tenant = await make_tenant(db, "Auto Busy Clinic")
    lead = await make_lead(db, tenant)
    await _connection(db, tenant)
    fake = FakeSheets(fail_status=429)
    monkeypatch.setattr(gsheets, "default_get", fake.get)
    monkeypatch.setattr(gsheets, "default_post", fake.post)

    with pytest.raises(SheetError) as excinfo:
        await gsheets_jobs.handle_sheets_append(_job_stub(tenant.id, {"lead_id": str(lead.id)}))
    assert excinfo.value.retryable is True


def _job_stub(tenant_id, payload):
    from types import SimpleNamespace

    return SimpleNamespace(tenant_id=tenant_id, payload=payload, job_type="sheets.append_lead")
