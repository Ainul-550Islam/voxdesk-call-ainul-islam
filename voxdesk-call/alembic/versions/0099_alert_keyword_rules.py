"""Alert rules gain a params column, for the keyword rule type.

Revision ID: 0099_alert_keyword_rules
Revises: 0098_knowledge_gaps
Create Date: 2026-12-30

One nullable-free JSON column and nothing else. The alternative — four typed
columns (``keywords``, ``match_mode``, ``boundary``, ``case_sensitive``) — would
mean a second migration the day a third metric needs a parameter, and every one of
those columns would be dead weight on the eight metric rules that already exist.

``server_default='{}'`` matters: existing rows are read by the evaluator, which
calls ``dict(row.params or {})``, so a NULL would be survivable — but a NOT NULL
column with a default is the honest schema for "every rule has a configuration
object, most of them empty".

No index: the column is never queried, only read with its row.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0099_alert_keyword_rules"
down_revision = "0098_knowledge_gaps"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "alert_rules",
        sa.Column(
            "params",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("alert_rules", "params")
