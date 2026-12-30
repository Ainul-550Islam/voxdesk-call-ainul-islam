"""Calendly and Acuity calendar providers (Part 5 / P22).

Revision ID: 0097_booking_providers
Revises: 0096_digest

Adds CALENDLY and ACUITY to the native ``calendarprovidertype`` enum. The enum is
used by every table that stores a calendar provider, so the downgrade finds those
columns itself instead of listing them. It refuses to run while any row uses a new
provider: deleting a tenant's appointments to make a downgrade succeed would be
data loss, and the operator must decide that explicitly.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0097_booking_providers"
down_revision = "0096_digest"
branch_labels = None
depends_on = None

NEW_VALUES = ("CALENDLY", "ACUITY")
OLD_VALUES = (
    "GOOGLE", "GOOGLE_SERVICE_ACCOUNT", "MICROSOFT", "CALCOM", "INTERNAL",
)


def _provider_columns(bind) -> list[tuple[str, str]]:
    rows = bind.execute(
        sa.text(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND udt_name = 'calendarprovidertype'"
        )
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for value in NEW_VALUES:
            op.execute(f"ALTER TYPE calendarprovidertype ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    columns = _provider_columns(bind)
    for table, column in columns:
        in_use = bind.execute(
            sa.text(f'SELECT count(*) FROM "{table}" WHERE "{column}"::text IN (\'CALENDLY\', \'ACUITY\')')
        ).scalar()
        if in_use:
            raise RuntimeError(
                f"cannot downgrade: {in_use} row(s) in {table}.{column} use CALENDLY or ACUITY. "
                "Move or delete those connections first."
            )
    # PostgreSQL cannot drop an enum value, so the type is rebuilt without the new values.
    op.execute("ALTER TYPE calendarprovidertype RENAME TO calendarprovidertype_old")
    values = ", ".join(f"'{v}'" for v in OLD_VALUES)
    op.execute(f"CREATE TYPE calendarprovidertype AS ENUM ({values})")
    for table, column in columns:
        op.execute(
            f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE calendarprovidertype '
            f'USING "{column}"::text::calendarprovidertype'
        )
    op.execute("DROP TYPE calendarprovidertype_old")
