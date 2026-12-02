"""Bounded, allowlisted contact-filter evaluation on an already scoped record.

This implementation evaluates in Python only. It does not compile SQL, fetch
leads, authenticate a request, enforce tenant scope, enqueue events or persist
enrollments. Callers must provide only explicitly approved filterable fields
and enforce tenant/environment authorization before reading a lead.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .outcomes import MetricCondition, metric_matches


_OPERATORS = frozenset({"=", "≠", ">", "≥", "<", "≤", "contains", "not_contains", "exists", "not_exists"})


@dataclass(frozen=True)
class FilterTerm:
    field: str
    operator: str
    value: Any = None


def validate_filter(terms: tuple[FilterTerm, ...], *, allowed_fields: frozenset[str]) -> None:
    if not isinstance(terms, tuple) or len(terms) > 100:
        raise ValueError("terms must be a tuple of at most 100 filters")
    if not isinstance(allowed_fields, frozenset) or any(not isinstance(s, str) or not s.strip() for s in allowed_fields):
        raise ValueError("allowed_fields must be an explicit frozen set")
    for term in terms:
        if not isinstance(term, FilterTerm) or not isinstance(term.field, str) or term.field not in allowed_fields:
            raise ValueError("filter field not allowed")
        if term.field == "custom.":
            raise ValueError("empty custom field name")
        if not isinstance(term.operator, str) or term.operator not in _OPERATORS:
            raise ValueError("unsupported filter operator")
        if term.operator not in {"exists", "not_exists"} and (term.value is None or not isinstance(term.value, (str, int, float, bool))):
            raise ValueError("comparison needs a scalar value")


def matches_contact(terms: tuple[FilterTerm, ...], record: Mapping[str, Any], *,
                    allowed_fields: frozenset[str]) -> bool:
    """AND all terms over flat fields and ``custom.<key>`` custom fields.

    Empty terms match all already-scoped records. Missing fields do not satisfy
    comparisons; ``not_exists`` explicitly matches missing or null. Values in
    ``record`` are never interpolated into SQL or Python source.
    """
    validate_filter(terms, allowed_fields=allowed_fields)
    if not isinstance(record, Mapping):
        raise ValueError("record must be a mapping")
    custom = record.get("custom_fields", {})
    if not isinstance(custom, Mapping):
        raise ValueError("custom_fields must be a mapping")
    for term in terms:
        values: dict[str, Any] = {}
        if term.field.startswith("custom."):
            name = term.field[len("custom."):]
            if not name:
                raise ValueError("empty custom field name")
            if name in custom:
                values[term.field] = custom[name]
        elif term.field in record:
            values[term.field] = record[term.field]
        if not metric_matches(MetricCondition(term.field, term.operator, term.value), values):
            return False
    return True
