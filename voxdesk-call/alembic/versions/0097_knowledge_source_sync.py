"""Knowledge-source sync bookkeeping + RLS on the knowledge tables.

Revision ID: 0097_knowledge_source_sync
Revises: 0091_call_debug_pcap_metadata
Create Date: 2026-12-26

Why this migration exists
-------------------------
``POST /api/kb/collections/{id}/sources`` wrote ``sync_status='pending'`` and
nothing ever advanced it: there was no worker, and no place to keep the
connector's incremental cursor. ``app/knowledge/sync_jobs`` is that worker;
this revision gives it the two columns it needs and puts the collection tables
under the same row-level security policy as every other tenant table.

* ``sync_cursor`` — provider-defined, opaque, nullable. Drive (page token),
  OneDrive (deltaLink) and Notion (last ``last_edited_time``) all mean "resume
  from here". ``NULL`` means "first pass".
* ``documents_synced`` — cumulative count, so the sync-status endpoint is one
  row read instead of a document scan.

RLS: ``knowledge_collections`` and ``knowledge_collection_sources`` were
created in 0037 without a policy. They are tenant-scoped tables holding
customer documents' provenance, so they get the standard
``<table>_tenant_isolation`` policy, guarded so the migration is re-runnable.

Audit enum: ``knowledge_source_synced`` is appended to the existing
``auditaction`` type (``ALTER TYPE ... ADD VALUE`` outside the transaction on
PostgreSQL; skipped on SQLite).
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0097_knowledge_source_sync"
down_revision = "0091_call_debug_pcap_metadata"
branch_labels = None
depends_on = None

#: Tables that hold tenant data and had no policy before this revision.
RLS_TABLES = ("knowledge_collections", "knowledge_collection_sources")

NEW_AUDIT_ACTIONS = ("KNOWLEDGE_SOURCE_SYNCED",)

#: ``crmprovidertype`` gains ActiveCampaign (P0). PostgreSQL enum members are
#: appended, never re-created: a re-created type would rewrite every CRM row.
NEW_CRM_PROVIDERS = ("ACTIVE_CAMPAIGN",)


def _enable_rls(table: str) -> None:
    """Standard tenant-isolation policy, idempotent."""
    op.execute(
        sa.text(
            f"""
            DO $$
            BEGIN
                ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
                ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
                IF NOT EXISTS (
                    SELECT 1 FROM pg_policies
                    WHERE tablename = '{table}'
                      AND policyname = '{table}_tenant_isolation'
                ) THEN
                    CREATE POLICY {table}_tenant_isolation ON {table}
                        USING (tenant_id::text = current_setting('app.tenant_id', true))
                        WITH CHECK (tenant_id::text = current_setting('app.tenant_id', true));
                END IF;
            END
            $$
            """
        )
    )


def upgrade() -> None:
    bind = op.get_bind()

    if bind.dialect.name == "postgresql":
        # ADD VALUE cannot run inside a transaction block on older PostgreSQL.
        with op.get_context().autocommit_block():
            for value in NEW_AUDIT_ACTIONS:
                op.execute(f"ALTER TYPE auditaction ADD VALUE IF NOT EXISTS '{value}'")
            for value in NEW_CRM_PROVIDERS:
                op.execute(f"ALTER TYPE crmprovidertype ADD VALUE IF NOT EXISTS '{value}'")

    op.add_column(
        "knowledge_collection_sources",
        sa.Column("sync_cursor", sa.Text(), nullable=True),
    )
    op.add_column(
        "knowledge_collection_sources",
        sa.Column(
            "documents_synced", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    # The sync worker claims work by (collection, status); the collection's own
    # sync-status endpoint filters on the same pair.
    op.create_index(
        "ix_kb_coll_src_sync_status",
        "knowledge_collection_sources",
        ["collection_id", "sync_status"],
    )

    if bind.dialect.name == "postgresql":
        for table in RLS_TABLES:
            _enable_rls(table)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table in RLS_TABLES:
            op.execute(
                sa.text(
                    f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"
                )
            )
            op.execute(sa.text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))
    op.drop_index("ix_kb_coll_src_sync_status", table_name="knowledge_collection_sources")
    op.drop_column("knowledge_collection_sources", "documents_synced")
    op.drop_column("knowledge_collection_sources", "sync_cursor")
    # The audit and CRM-provider enum members are intentionally NOT removed:
    # PostgreSQL has no DROP VALUE, and a historical audit row or CRM
    # integration may already reference them.
