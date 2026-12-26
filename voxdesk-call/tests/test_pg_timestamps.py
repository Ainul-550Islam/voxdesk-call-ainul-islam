"""Aware datetimes must be storable in naive columns on PostgreSQL."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import settings
from app.db import pg_timestamps


def test_aware_values_are_converted_to_utc():
    dhaka = timezone(timedelta(hours=6))
    aware = datetime(2026, 6, 15, 18, 0, 0, 123456, tzinfo=dhaka)
    stored = pg_timestamps.decode(pg_timestamps.encode(aware))
    assert stored == datetime(2026, 6, 15, 12, 0, 0, 123456)


def test_naive_and_extreme_values_round_trip():
    for value in (datetime(1999, 12, 31, 23, 59, 59, 999999), datetime.min, datetime.max):
        assert pg_timestamps.decode(pg_timestamps.encode(value)) == value


@pytest.mark.skipif(not settings.database_url.startswith("postgresql"),
                    reason="needs a migrated PostgreSQL in DATABASE_URL")
async def test_a_call_session_can_be_written_to_postgres():
    from app.db.models import Tenant
    from app.db.session import get_sessionmaker
    from app.db.telephony_models import TelephonyCallSession

    async with get_sessionmaker()() as db:
        tenant = Tenant(name="pg-timestamps", twilio_number="+1999" + uuid.uuid4().hex[:8])
        db.add(tenant)
        await db.flush()
        row = TelephonyCallSession(
            id=uuid.uuid4(), tenant_id=tenant.id, provider="TWILIO",
            provider_call_id=uuid.uuid4().hex, direction="OUTBOUND",
            from_number="+15550000001", to_number="+15550000002", status="RINGING")
        db.add(row)
        await db.flush()  # created_at / updated_at default to aware UTC
        await db.refresh(row)
        assert row.created_at.utcoffset() == timedelta(0)  # the models read UTC back
        assert abs(datetime.now(timezone.utc) - row.created_at) < timedelta(minutes=1)
        await db.rollback()
