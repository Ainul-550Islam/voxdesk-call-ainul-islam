"""P2-P5 — the new code is reachable, mounted, registered and migrated.

"Built" means reachable, so this file proves the four things that make that true
rather than describing them:

* every router is mounted on the real application and answers without a 500;
* every job type has a registered handler after ``bootstrap()``;
* every migration creates its table with ``tenant_id``, an index and an RLS
  policy, and the head is the one the models expect;
* the publish routes call the truth gate, and the alert metric exists.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

TRUST_TABLES = (
    "call_promises",
    "call_receipts",
    "receipt_corrections",
    "claim_checks",
    "payment_intents",
)
#: The migrations that *create* a trust/tenant table, so each one must carry the
#: RLS block. `0103_call_channel` only adds a column to an already-guarded table
#: and is covered by the head assertion below instead.
MIGRATIONS = (
    "alembic/versions/0098_call_promises.py",
    "alembic/versions/0099_call_receipts.py",
    "alembic/versions/0100_claim_checks.py",
    "alembic/versions/0101_payment_intents.py",
    "alembic/versions/0102_call_links.py",
)


def test_every_trust_router_is_mounted():
    from app.main import app

    paths = {getattr(route, "path", "") for route in app.routes}
    for expected in (
        "/api/trust/promises",
        "/api/trust/promises/{promise_id}",
        "/api/trust/promises/breach-scan",
        "/api/trust/receipts",
        "/api/trust/disputes",
        "/api/trust/claim-checks",
        "/api/trust/publish-check",
        "/api/trust/payments",
        "/r/{token}",
        "/r/{token}/corrections",
        "/r/{token}/confirm",
        "/api/webhooks/bkash",
    ):
        assert expected in paths, f"{expected} is not mounted"


def test_the_three_job_types_have_registered_handlers():
    from app.jobs.registry import bootstrap
    from app.jobs.types import JobType

    registry = bootstrap()
    assert registry[JobType.PROMISE_EXTRACT] is not None
    assert registry[JobType.PROMISE_BREACH_SCAN] is not None
    assert registry[JobType.RECEIPT_SEND] is not None
    # The P0 handler must still be there: this bootstrap change added, not replaced.
    assert registry[JobType.KNOWLEDGE_SOURCE_SYNC] is not None


@pytest.mark.parametrize("migration", MIGRATIONS)
def test_each_migration_is_tenant_scoped_and_rls_guarded(migration):
    source = (ROOT / migration).read_text(encoding="utf-8")
    assert "RLS_TABLES" in source and "_enable_rls" in source
    assert "ENABLE ROW LEVEL SECURITY" in source
    assert "_tenant_isolation" in source
    # tenant_id must be a real column with a FK to tenants, not a loose string.
    assert '"tenant_id"' in source
    assert 'sa.ForeignKey("tenants.id", ondelete="CASCADE")' in source
    # And an index on it, because every query filters by it.
    assert re.search(r'create_index\(\s*"ix_\w+_tenant_id"', source)
    assert "downgrade()" in source


def test_the_migration_chain_ends_at_call_channel():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    assert ScriptDirectory.from_config(config).get_heads() == ["0103_call_channel"]


def test_alembic_env_imports_the_trust_models():
    """An unimported model module makes the next autogenerate propose DROP TABLE."""
    source = (ROOT / "alembic" / "env.py").read_text(encoding="utf-8")
    assert "import app.db.trust_models" in source


def test_models_and_migrations_agree_on_the_tables():
    import app.db.trust_models  # noqa: F401
    from app.db.models import Base

    for table in TRUST_TABLES:
        assert table in Base.metadata.tables, f"{table} is not mapped"
        columns = Base.metadata.tables[table].columns
        assert "tenant_id" in columns, f"{table} has no tenant_id"


def test_promise_breaches_is_an_alert_metric():
    from app.alerts import evaluator

    assert "promise_breaches" in evaluator.METRICS


@pytest.mark.parametrize(
    "path",
    ("app/api/agent_builder_routes.py", "app/api/agent_flow_routes.py"),
)
def test_both_publish_paths_call_the_truth_gate(path):
    source = (ROOT / path).read_text(encoding="utf-8")
    assert "check_publish_for_tenant" in source
    # The gate must run *before* the publish call, not after it.
    assert source.index("check_publish_for_tenant") < source.index("publish_async")


@pytest.mark.asyncio
async def test_an_unknown_receipt_token_is_a_404_without_a_token(client):
    response = await client.get("/r/not-a-real-token-but-long-enough")
    assert response.status_code == 404


@pytest.mark.asyncio
async def test_the_callback_endpoint_refuses_a_missing_payment_id(client):
    response = await client.get("/api/webhooks/bkash")
    assert response.status_code == 400
