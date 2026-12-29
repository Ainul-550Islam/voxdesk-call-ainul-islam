"""Public call links: the call_links table (P11).

Revision ID: 0102_call_links
Revises: 0101_payment_intents
Create Date: 2026-12-27

The build plan numbered this revision ``0105``. The repository's head is
``0101_payment_intents``, so the number here is the next one in the real chain
rather than the number in the plan — the plan itself says "rename number if
needed", and a gap in an Alembic chain is a fork waiting to happen.

What the table is for
---------------------
A public call link spends money on every minute that a stranger keeps talking.
The limits therefore live on the row and are enforced by the server before a call
is created: ``max_call_seconds`` (session length), ``daily_minutes_cap`` (minutes
per link per day), ``enabled`` (kill switch) and ``widget_key_id`` (the credential
the public page uses — revoking the link revokes the key).

``slug`` is unique and unguessable; it is the only public identifier and it
carries nothing about the tenant, the agent or a sequence.

RLS: tenant-scoped like every other table here. The public ``GET /c/<slug>`` path
reads through the service, which installs tenant context first.

Audit enum: ``call_link_created``, ``call_link_rotated``, ``call_link_disabled``.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0102_call_links"
down_revision = "0101_payment_intents"
branch_labels = None
depends_on = None

RLS_TABLES = ("call_links",)
# SQLAlchemy persists the AuditAction *member name* (`LOGIN_SUCCESS`), not its
# lower-case value, so these labels are the names. A lower-case label is valid
# SQL and invisible on SQLite — it only fails when a real PostgreSQL request
# writes the row (`tests/test_identity_migrations.py` is the guard).
NEW_AUDIT_ACTIONS = (
    "CALL_LINK_CREATED",
    "CALL_LINK_ROTATED",
    "CALL_LINK_DISABLED",
)


def _enable_rls(table: str) -> None:
    op.execute(
        sa.text(
            f"""
            DO $$
            BEGIN
                ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
                ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
                IF NOT EXISTS (
                    SELECT 1 FROM pg_policies
                    WHERE tablename = '{table}' AND policyname = '{table}_tenant_isolation'
                ) THEN
                    CREATE POLICY {table}_tenant_isolation ON {table}
                        USING (tenant_id = current_setting('app.tenant_id', true)::uuid)
                        WITH CHECK (tenant_id = current_setting('app.tenant_id', true)::uuid);
                END IF;
            END
            $$
            """
        )
    )


def _in_list(values: tuple[str, ...]) -> str:
    return "(" + ",".join(f"'{value}'" for value in values) + ")"


def upgrade() -> None:
    bind = op.get_bind()

    if bind.dialect.name == "postgresql":
        with op.get_context().autocommit_block():
            for value in NEW_AUDIT_ACTIONS:
                op.execute(f"ALTER TYPE auditaction ADD VALUE IF NOT EXISTS '{value}'")

    op.create_table(
        "call_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "environment_id",
            sa.Uuid(),
            sa.ForeignKey("environments.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("agent_id", sa.String(120), nullable=False),
        sa.Column(
            "widget_key_id",
            sa.Uuid(),
            sa.ForeignKey("public_widget_keys.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("slug", sa.String(32), nullable=False),
        sa.Column("label", sa.String(160), nullable=False, server_default=""),
        sa.Column("language", sa.String(8), nullable=False, server_default="auto"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("max_call_seconds", sa.Integer(), nullable=False, server_default="600"),
        sa.Column("daily_minutes_cap", sa.Integer(), nullable=False, server_default="60"),
        sa.Column(
            "recording_notice", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column("rotation_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_by_email", sa.String(255), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_call_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("slug", name="uq_call_links_slug"),
        # The bounds are also validated in the API; a CHECK here means a bad row
        # cannot be created by a script that bypasses the API.
        sa.CheckConstraint(
            "max_call_seconds BETWEEN 30 AND 1800", name="ck_call_links_max_seconds"
        ),
        sa.CheckConstraint(
            "daily_minutes_cap BETWEEN 1 AND 600", name="ck_call_links_daily_cap"
        ),
        sa.CheckConstraint(
            f"language IN {_in_list(('auto', 'bn', 'en'))}", name="ck_call_links_language"
        ),
    )
    op.create_index("ix_call_links_tenant_id", "call_links", ["tenant_id"])
    op.create_index("ix_call_links_environment_id", "call_links", ["environment_id"])
    op.create_index("ix_call_links_widget_key_id", "call_links", ["widget_key_id"])
    op.create_index("ix_call_links_slug", "call_links", ["slug"])
    op.create_index("ix_call_links_tenant_enabled", "call_links", ["tenant_id", "enabled"])
    op.create_index("ix_call_links_slug_enabled", "call_links", ["slug", "enabled"])
    op.create_index("ix_call_links_agent", "call_links", ["tenant_id", "agent_id"])

    if bind.dialect.name == "postgresql":
        for table in RLS_TABLES:
            _enable_rls(table)
        # The public page resolves a link by slug before any tenant is known.
        # This narrow second policy permits exactly the slug the request carries
        # (`app.call_link_slug`), the same shape as `public_webhook_lookup`; the
        # service installs the tenant context before it touches any other row.
        op.execute(
            sa.text(
                "DO $$ BEGIN "
                "IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'call_links' "
                "AND policyname = 'public_call_link_lookup') THEN "
                "CREATE POLICY public_call_link_lookup ON call_links "
                "USING (slug = current_setting('app.call_link_slug', true)); "
                "END IF; END $$;"
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(sa.text("DROP POLICY IF EXISTS public_call_link_lookup ON call_links"))
        for table in RLS_TABLES:
            op.execute(sa.text(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"))
            op.execute(sa.text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))
    for index in (
        "ix_call_links_agent",
        "ix_call_links_slug_enabled",
        "ix_call_links_tenant_enabled",
        "ix_call_links_slug",
        "ix_call_links_widget_key_id",
        "ix_call_links_environment_id",
        "ix_call_links_tenant_id",
    ):
        op.drop_index(index, table_name="call_links")
    op.drop_table("call_links")
