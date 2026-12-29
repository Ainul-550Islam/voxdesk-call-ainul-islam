"""Give every call a channel: phone, web or whatsapp (P12).

Revision ID: 0103_call_channel
Revises: 0102_call_links
Create Date: 2026-12-27

The build plan numbered this revision ``0106``. The real chain's head is
``0102_call_links`` (P11 landed first, and it was renumbered for the same
reason), so this one follows it directly — a hole in an Alembic chain is a
fork waiting to happen.

Why the column exists
---------------------
Until now a call's origin was inferred from proxies: a browser call carries
``from_number = 'web'`` and ``direction = 'web'``, a phone call carries two
E.164 numbers. That inference broke the moment WhatsApp voice arrived, because
a WhatsApp call also carries E.164 numbers — just prefixed ``whatsapp:``. Three
different products (PSTN minutes, browser sessions, WhatsApp voice) cannot share
one billing and reporting column that nobody can write down, so the origin gets
its own column and is written explicitly by whoever creates the call.

``String(16)`` with a CHECK, not a PostgreSQL enum: the value set is closed and
short, and a CHECK constraint can be widened by a later revision without the
``ALTER TYPE ... ADD VALUE`` dance that cannot run inside a transaction block.
``messages.channel`` (``app/db/models.py``) already uses exactly this shape.

Backfill
--------
Existing rows are not guessed. A browser call is identifiable from data the web
call service wrote itself (``from_number = 'web'``), so those rows are relabelled
``web``; everything else is genuinely a phone call and keeps the default. No row
is labelled ``whatsapp`` because no WhatsApp call exists before this revision.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0103_call_channel"
down_revision = "0102_call_links"
branch_labels = None
depends_on = None

CHANNELS = ("phone", "web", "whatsapp")


def upgrade() -> None:
    op.add_column(
        "calls",
        sa.Column(
            "channel",
            sa.String(length=16),
            nullable=False,
            server_default="phone",
        ),
    )
    op.create_check_constraint(
        "ck_calls_channel",
        "calls",
        "channel IN (" + ",".join(f"'{value}'" for value in CHANNELS) + ")",
    )
    op.create_index("ix_calls_tenant_channel", "calls", ["tenant_id", "channel"])

    # `app/telephony/web_call.py` is the only writer that produces this marker,
    # so the backfill states a fact rather than a guess. The extra `channel`
    # predicate keeps the statement a no-op if it is ever replayed.
    op.execute(
        sa.text(
            "UPDATE calls SET channel = 'web' "
            "WHERE from_number = 'web' AND channel = 'phone'"
        )
    )


def downgrade() -> None:
    op.drop_index("ix_calls_tenant_channel", table_name="calls")
    op.drop_constraint("ck_calls_channel", "calls", type_="check")
    op.drop_column("calls", "channel")
