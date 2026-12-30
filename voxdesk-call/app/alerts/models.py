# File: app/alerts/models.py — the alert tables, re-exported for the spec path
"""Alert tables, and the keyword rule type that lives beside them.

The tables are declared once, in :mod:`app.db.monitoring_models`, next to the
live-scoring and batch-test tables they are created with. This module exists
because the spec names it: a second ``class AlertRule(Base)`` here would be a
second mapping for one table and would fail at import time with
``Table 'alert_rules' is already defined``.

F17's keyword rule type is not a new table: it is the existing ``alert_rules`` row
with ``metric = 'keyword'`` and a ``params`` JSON column holding the keyword list,
so this module re-exports the matching primitive too. A tenant asked for "tell me
when a caller says cancel", not for a second kind of rule object.
"""

from app.alerts.keywords import (
    KEYWORD_METRIC,
    KeywordRuleError,
    KeywordSpec,
    match_keywords,
    parse_keyword_params,
)
from app.db.monitoring_models import AlertEvent, AlertRule

__all__ = [
    "AlertEvent",
    "AlertRule",
    "KEYWORD_METRIC",
    "KeywordRuleError",
    "KeywordSpec",
    "match_keywords",
    "parse_keyword_params",
]
