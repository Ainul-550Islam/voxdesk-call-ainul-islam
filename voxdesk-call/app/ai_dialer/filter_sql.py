"""Conservative SQL prefilter for the AI Dialer contact-filter DSL.

All returned SQL expressions use SQLAlchemy bound parameters. This function
only produces a *necessary* predicate and must always be followed by the full
Python `matches_contact` evaluation. It never adds tenant/environment filters:
callers must apply these separately in the same query and enforce RLS. Only
explicit, trusted SQLAlchemy column mappings may be passed. Custom fields,
text comparisons, floats, and uncertain types stay in Python to avoid SQL vs
Python Unicode, precision and null-semantics discrepancies.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from sqlalchemy import and_, true
from sqlalchemy.sql.elements import ColumnElement

from .filters import FilterTerm, validate_filter


@dataclass(frozen=True)
class CompiledPrefilter:
    predicate: ColumnElement[bool]
    compiled_terms: int
    total_terms: int


def compile_prefilter(terms: tuple[FilterTerm, ...], *, allowed_fields: frozenset[str],
                      columns: Mapping[str, ColumnElement]) -> CompiledPrefilter:
    """Build AND prefilter with no false negatives for supported scalar columns.

    SQL execution must bind tenant and environment and project the full record
    for a final Python check. A true predicate means no usable SQL optimization,
    not that all records match. Never treat user field names as SQL identifiers.
    This deliberately does not compile JSON custom fields.
    """
    validate_filter(terms, allowed_fields=allowed_fields)
    if not isinstance(columns, Mapping):
        raise ValueError("columns must be an explicit trusted mapping")
    for field, column in columns.items():
        if not isinstance(field, str) or field not in allowed_fields or field.startswith("custom.") or not isinstance(column, ColumnElement):
            raise ValueError("invalid trusted column mapping")
    expressions: list[ColumnElement[bool]] = []
    for term in terms:
        column = columns.get(term.field)
        if column is None:
            continue
        if term.operator == "exists":
            expressions.append(column.is_not(None))
            continue
        if term.operator == "not_exists":
            expressions.append(column.is_(None))
            continue
        try:
            is_integer = column.type.python_type is int
        except (AttributeError, NotImplementedError):
            is_integer = False
        value = term.value
        if not is_integer or type(value) is not int or not -(2**63) <= value < 2**63:
            continue
        if term.operator == ">":
            expressions.append(column > value)
        elif term.operator == "≥":
            expressions.append(column >= value)
        elif term.operator == "<":
            expressions.append(column < value)
        elif term.operator == "≤":
            expressions.append(column <= value)
    return CompiledPrefilter(and_(*expressions) if expressions else true(), len(expressions), len(terms))
