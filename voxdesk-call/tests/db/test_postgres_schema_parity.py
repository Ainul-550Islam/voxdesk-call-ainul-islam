"""The schema ``alembic upgrade head`` builds must accept every value the models write.

The unit tests run on SQLite, which ignores column types, enum labels, CHECK lists and
widths, so a model that writes something PostgreSQL rejects passes every test and then
fails in production. Point ``VOXDESK_PG_PARITY_URL`` at a PostgreSQL database that has
been migrated to head, for example::

    VOXDESK_PG_PARITY_URL=postgresql+asyncpg://user:pass@localhost/voxdesk pytest tests/db/test_postgres_schema_parity.py

These checks cover only changes that make a write fail: a missing enum label, a CHECK
list that is narrower than the model's, a text value going into a JSON column, and a
column narrower than the model's length. Extra indexes, missing foreign keys and
looser nullability do not break a write and are not asserted here.
"""

from __future__ import annotations

import os
import re

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

URL = os.environ.get("VOXDESK_PG_PARITY_URL")
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(not URL, reason="set VOXDESK_PG_PARITY_URL to a PostgreSQL database migrated to head"),
]

_LITERALS = re.compile(r"'([^']*)'")


def _metadata() -> sa.MetaData:
    from app.db.models import Base
    from app.main import app  # noqa: F401  (importing the app registers every model module)

    return Base.metadata


async def _fetch(query: str) -> list[tuple]:
    engine = create_async_engine(URL)
    try:
        async with engine.connect() as conn:
            return [tuple(row) for row in (await conn.execute(sa.text(query))).all()]
    finally:
        await engine.dispose()


async def test_every_native_enum_label_the_models_write_exists_in_the_database() -> None:
    labels: dict[str, set[str]] = {}
    for type_name, label in await _fetch(
        "select t.typname, e.enumlabel from pg_enum e join pg_type t on t.oid = e.enumtypid"
    ):
        labels.setdefault(type_name, set()).add(label)
    problems = []
    for table in _metadata().tables.values():
        for column in table.columns:
            kind = column.type
            if isinstance(kind, sa.Enum) and kind.native_enum:
                missing = set(kind.enums) - labels.get(kind.name, set())
                if missing:
                    problems.append(f"{table.name}.{column.name} ({kind.name}): {sorted(missing)}")
    assert not problems, "enum labels missing in PostgreSQL:\n" + "\n".join(problems)


async def test_check_constraints_allow_every_value_the_models_allow() -> None:
    database = {
        (table.split(".")[-1].strip('"'), name): definition
        for table, name, definition in await _fetch(
            "select conrelid::regclass::text, conname, pg_get_constraintdef(oid) from pg_constraint where contype = 'c'"
        )
    }
    problems = []
    for table in _metadata().tables.values():
        for constraint in table.constraints:
            if isinstance(constraint, sa.CheckConstraint) and constraint.name:
                definition = database.get((table.name, str(constraint.name)))
                if definition is None:
                    continue  # a missing constraint is looser, never a failed write
                gap = set(_LITERALS.findall(str(constraint.sqltext))) - set(_LITERALS.findall(definition))
                if gap:
                    problems.append(f"{table.name}.{constraint.name}: {sorted(gap)}")
    assert not problems, "CHECK constraints narrower than the model:\n" + "\n".join(problems)


async def test_text_columns_are_not_json_and_are_not_narrower_than_the_models() -> None:
    columns = {
        (table, column): (data_type, length)
        for table, column, data_type, length in await _fetch(
            "select table_name, column_name, data_type, character_maximum_length "
            "from information_schema.columns where table_schema = 'public'"
        )
    }
    problems = []
    for table in _metadata().tables.values():
        for column in table.columns:
            found = columns.get((table.name, column.name))
            if found is None or not isinstance(column.type, sa.String):
                continue
            data_type, length = found
            if data_type in ("json", "jsonb"):
                problems.append(f"{table.name}.{column.name}: model writes text, database column is {data_type}")
            elif column.type.length and length and length < column.type.length:
                problems.append(f"{table.name}.{column.name}: database holds {length}, model allows {column.type.length}")
    assert not problems, "\n".join(problems)
