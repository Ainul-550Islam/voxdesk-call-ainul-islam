"""Make the PostgreSQL schema accept what the models write.

Found by comparing the ORM metadata with a database built by ``alembic upgrade head``;
the SQLite-backed tests cannot see any of these because SQLite ignores column types,
enum labels and widths.

* ``wl_domain_checks.detail`` was JSON, but the code stores a plain verdict string, so
  every custom-domain check failed with "invalid input syntax for type json".
* ``calls.direction`` is a native enum with only INBOUND/OUTBOUND, but browser calls
  write ``web``, so creating a web call failed.
* ``phone_numbers`` CHECK constraints rejected the ``sip`` provider and the
  ``active``/``provisioning``/``release_failed`` statuses the provisioning code writes,
  and the provider/status columns were narrower than the model declares.

Downgrade restores the JSON column and the previous column widths only where that cannot
lose data. PostgreSQL cannot drop enum labels, and narrowing the CHECK lists could
fail on rows already using the new values, so those stay.

Revision ID: 0092_postgres_model_alignment
Revises: 0091_call_debug_pcap_metadata
"""
from __future__ import annotations

from alembic import op

revision = "0092_postgres_model_alignment"
down_revision = "0091_call_debug_pcap_metadata"
branch_labels = None
depends_on = None

_PROVIDERS = "'twilio', 'telnyx', 'vonage', 'sip'"
_STATUSES = (
    "'available', 'reserved', 'provisioned', 'assigned', 'active', "
    "'provisioning', 'release_failed', 'released'"
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        "ALTER TABLE wl_domain_checks ALTER COLUMN detail TYPE VARCHAR(400) "
        "USING left(coalesce(detail #>> '{}', ''), 400)"
    )
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE calldirection ADD VALUE IF NOT EXISTS 'web'")
        op.execute("ALTER TYPE calldirection ADD VALUE IF NOT EXISTS 'WEB'")
    op.execute("ALTER TABLE phone_numbers ALTER COLUMN provider TYPE VARCHAR(20)")
    op.execute("ALTER TABLE phone_numbers ALTER COLUMN status TYPE VARCHAR(24)")
    op.execute("ALTER TABLE phone_numbers DROP CONSTRAINT IF EXISTS ck_phone_numbers_provider")
    op.execute(f"ALTER TABLE phone_numbers ADD CONSTRAINT ck_phone_numbers_provider CHECK (provider IN ({_PROVIDERS}))")
    op.execute("ALTER TABLE phone_numbers DROP CONSTRAINT IF EXISTS ck_phone_numbers_status")
    op.execute(f"ALTER TABLE phone_numbers ADD CONSTRAINT ck_phone_numbers_status CHECK (status IN ({_STATUSES}))")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(
        "ALTER TABLE wl_domain_checks ALTER COLUMN detail TYPE JSON USING to_json(detail)"
    )
