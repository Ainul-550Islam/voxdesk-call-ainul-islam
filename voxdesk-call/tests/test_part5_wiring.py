"""Part 5 wiring: routers mounted, handlers registered, nav and pages linked, screening in the call path.

Covers P18 (site setup), P19 (self-test), P20 (spam shield) and P21 (owner call summaries).
"""

from __future__ import annotations

import pathlib

from app.jobs.registry import bootstrap
from app.jobs.types import JobType

REPO = pathlib.Path(__file__).resolve().parents[1]
DASH = REPO / "dashboard-next"


def _routes():
    from app.main import app

    return {(route.path, method) for route in app.routes if hasattr(route, "methods") for method in route.methods or ()}


def test_site_setup_and_selftest_routes_are_mounted():
    routes = _routes()
    assert ("/api/site-setup/drafts", "POST") in routes
    assert ("/api/site-setup/drafts/{draft_id}/publish", "POST") in routes
    assert ("/api/site-setup/drafts/{draft_id}/selftest", "POST") in routes
    assert ("/api/site-setup/selftests/{run_id}", "GET") in routes


def test_spam_shield_routes_are_mounted():
    routes = _routes()
    assert ("/api/spam/entries", "POST") in routes
    assert ("/api/spam/events/{event_id}/reverse", "POST") in routes


def test_digest_routes_are_mounted():
    routes = _routes()
    assert ("/api/digest/preferences", "POST") in routes
    assert ("/api/digest/preferences/{pref_id}/verify", "POST") in routes


def test_site_setup_selftest_and_digest_jobs_are_known_and_registered():
    for job_type in (JobType.SITE_SETUP, JobType.SELFTEST_RUN, JobType.CALL_DIGEST):
        assert job_type in JobType.ALL
    handlers = bootstrap()
    for job_type in (JobType.SITE_SETUP, JobType.SELFTEST_RUN, JobType.CALL_DIGEST):
        assert job_type in handlers


def test_setup_scorecard_is_linked_from_the_setup_page():
    page = (DASH / "app" / "dashboard" / "setup" / "page.tsx").read_text(encoding="utf-8")
    assert "/dashboard/setup/test" in page
    assert (DASH / "app" / "dashboard" / "setup" / "test" / "page.tsx").exists()


def test_nav_links_every_part5_page():
    nav = (DASH / "components" / "shell-nav.tsx").read_text(encoding="utf-8")
    for href in ("/dashboard/setup", "/dashboard/spam", "/dashboard/digest"):
        assert f'"{href}"' in nav, href
    for page in ("setup/page.tsx", "spam/page.tsx", "digest/page.tsx"):
        assert (DASH / "app" / "dashboard" / page).exists(), page


def test_inbound_call_is_screened_before_any_call_row_or_stream():
    source = (REPO / "app" / "telephony" / "twilio_handler.py").read_text(encoding="utf-8")
    screen = source.index("spam_shield.screen_inbound(")
    create = source.index("call = Call(\n            tenant_id=tenant.id,")
    stream = source.index("connect.stream(url=ws_url)")
    assert screen < create < stream


def test_post_call_enqueues_the_owner_digest_once_per_call():
    source = (REPO / "app" / "telephony" / "post_call.py").read_text(encoding="utf-8")
    assert "JobType.CALL_DIGEST" in source
    assert "max_attempts=1" in source


# ------------------------------------------------------------------- P22 ---

def test_calendly_and_acuity_are_registered_with_adapters_and_connection_fields():
    from app.api.appointment_routes import CONFIG_FIELDS, CREDENTIAL_FIELDS
    from app.db.models import CalendarProviderType
    from app.integrations.calendar.registry import PROVIDERS

    for provider in (CalendarProviderType.CALENDLY, CalendarProviderType.ACUITY):
        assert provider in PROVIDERS, provider
        assert provider in CREDENTIAL_FIELDS, provider
        assert provider in CONFIG_FIELDS, provider
        assert "booking_url" in CONFIG_FIELDS[provider]
    # Every provider in the enum has a connection allowlist, so none is reachable with unvetted fields.
    assert set(CalendarProviderType) <= set(CREDENTIAL_FIELDS)
    assert set(CalendarProviderType) <= set(CONFIG_FIELDS)


def test_the_booking_link_tool_is_offered_dispatchable_and_allowed_for_agents():
    from app.agent.functions import DISPATCHABLE_TOOLS, TOOL_SCHEMAS
    from app.ai.guardrails.tool_policy import agent_runtime_decision

    assert "send_booking_link" in DISPATCHABLE_TOOLS
    assert any(t["function"]["name"] == "send_booking_link" for t in TOOL_SCHEMAS)
    assert agent_runtime_decision("send_booking_link").allowed


def test_the_calendar_migration_is_the_head_and_adds_both_providers():
    source = (REPO / "alembic" / "versions" / "0097_booking_providers.py").read_text(encoding="utf-8")
    assert 'revision = "0097_booking_providers"' in source
    assert 'down_revision = "0096_digest"' in source
    assert '"CALENDLY", "ACUITY"' in source
