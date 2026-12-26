"""Let naive ``timestamp`` columns accept timezone-aware datetimes on PostgreSQL.

The models store UTC in ``timestamp without time zone`` columns, while much of the
code produces aware UTC values. SQLite takes either; asyncpg rejects the aware one.
This codec converts to UTC and drops the zone on the way in. Reads stay naive UTC.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

_EPOCH = datetime(2000, 1, 1)  # PostgreSQL's timestamp origin
_INFINITY = 2**63 - 1


def encode(value: date) -> tuple[int]:
    if value == datetime.max:
        return (_INFINITY,)
    if value == datetime.min:
        return (-_INFINITY - 1,)
    if not isinstance(value, datetime):
        value = datetime(value.year, value.month, value.day)
    if value.utcoffset() is not None:
        value = value.astimezone(timezone.utc)
    return ((value.replace(tzinfo=None) - _EPOCH) // timedelta(microseconds=1),)


def decode(data: tuple[int]) -> datetime:
    microseconds = data[0]
    if microseconds == _INFINITY:
        return datetime.max
    if microseconds == -_INFINITY - 1:
        return datetime.min
    return _EPOCH + timedelta(microseconds=microseconds)


def register(engine: AsyncEngine) -> AsyncEngine:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_codec(dbapi_connection, _record) -> None:
        dbapi_connection.run_async(
            lambda connection: connection.set_type_codec(
                "timestamp", schema="pg_catalog", format="tuple",
                encoder=encode, decoder=decode,
            )
        )

    return engine
