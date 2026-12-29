"""P13 wiring: every new P13 surface is reachable, not just present in a file.

* the vocabulary router is mounted on the application
* the dashboard page exists and is linked from the navigation
* the migration installs row-level security on the new table
"""
from __future__ import annotations

import re
from pathlib import Path

from app.main import app

ROOT = Path(__file__).resolve().parents[1]


def test_vocabulary_routes_are_mounted():
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/vocabulary/terms" in paths
    assert "/api/vocabulary/terms/import" in paths
    assert "/api/vocabulary/terms/{term_id}" in paths


def test_dashboard_page_exists_and_is_linked_from_nav():
    page = ROOT / "dashboard-next" / "app" / "dashboard" / "vocabulary" / "page.tsx"
    assert page.is_file()
    nav = (ROOT / "dashboard-next" / "components" / "shell-nav.tsx").read_text(encoding="utf-8")
    assert re.search(r'href:\s*"/dashboard/vocabulary"', nav)


def test_dashboard_client_calls_the_mounted_endpoints():
    api = (ROOT / "dashboard-next" / "lib" / "api.ts").read_text(encoding="utf-8")
    for endpoint in ("/api/vocabulary/terms", "/api/vocabulary/terms/import"):
        assert endpoint in api


def test_migration_enables_row_level_security():
    migration = (ROOT / "alembic" / "versions" / "0092_vocabulary_terms.py").read_text(encoding="utf-8")
    assert "ENABLE ROW LEVEL SECURITY" in migration
    assert "FORCE ROW LEVEL SECURITY" in migration
    assert "current_setting('app.tenant_id', true)" in migration
    assert 'down_revision = "0091_call_debug_pcap_metadata"' in migration


def test_vocabulary_model_is_registered_on_the_shared_metadata():
    from app.db.models import Base
    import app.db.accuracy_models  # noqa: F401

    assert "vocabulary_terms" in Base.metadata.tables
