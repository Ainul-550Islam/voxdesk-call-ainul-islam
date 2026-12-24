"""Validate model-proposed chart previews without executing model-authored SQL.

Preview only: no database access, no persistent proposal, no dashboard change.
A caller must enforce tenant permissions and perform approved persistence via
an appropriate existing workflow; this module does not provide that workflow.
"""
from __future__ import annotations

import re
import uuid
from typing import Any, Awaitable, Callable

from app.core.errors import BadRequestError
from app.db.models import CallDirection, CallStatus
from app.gdpr.redact import redact
from app.services import analytics_service, custom_dashboard_service

_ALLOWED_FIELDS = frozenset({"title", "metric", "dimension", "chart_type", "filters"})
_FILTER_KEYS = frozenset({"agent_id", "agent_version_id", "direction", "status", "booked", "escalated"})
_SECRET = re.compile(r"(?i)\b(?:vdk|vdsa|sk)_[A-Za-z0-9_-]{8,}\b|\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")


def _clean_text(value: str) -> str:
    return _SECRET.sub("[REDACTED]", redact(value).text)


def validate_chart_spec(raw: Any) -> dict[str, Any]:
    """Reject unknown keys, unbounded values, SQL and unsupported filters."""
    if not isinstance(raw, dict) or set(raw) - _ALLOWED_FIELDS:
        raise BadRequestError("Chart spec has unsupported fields")
    title, metric, dimension, chart = (raw.get(k) for k in ("title", "metric", "dimension", "chart_type"))
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 120:
        raise BadRequestError("Chart title must contain 1 to 120 characters")
    if not isinstance(metric, str) or metric not in analytics_service.ALLOWED_METRICS:
        raise BadRequestError("Unsupported metric")
    if not isinstance(dimension, str) or dimension not in analytics_service.ALLOWED_GROUP_DIMENSIONS:
        raise BadRequestError("Unsupported dimension")
    if not isinstance(chart, str) or chart not in custom_dashboard_service.ALLOWED_CHART_TYPES:
        raise BadRequestError("Unsupported chart type")
    filters = raw.get("filters", {})
    if not isinstance(filters, dict) or set(filters) - _FILTER_KEYS:
        raise BadRequestError("Unsupported filters")
    cleaned: dict[str, Any] = {}
    for key, value in filters.items():
        if key in {"agent_id", "agent_version_id"}:
            if not isinstance(value, str):
                raise BadRequestError("Invalid filter UUID")
            try:
                cleaned[key] = str(uuid.UUID(value))
            except (ValueError, AttributeError):
                raise BadRequestError("Invalid filter UUID") from None
        elif key == "direction":
            if not isinstance(value, str) or value not in {x.value for x in CallDirection}:
                raise BadRequestError("Invalid direction")
            cleaned[key] = value
        elif key == "status":
            if not isinstance(value, str) or value not in {x.value for x in CallStatus}:
                raise BadRequestError("Invalid call status")
            cleaned[key] = value
        elif type(value) is bool:
            cleaned[key] = value
        else:
            raise BadRequestError("Boolean filter must be a boolean")
    widget = custom_dashboard_service._validate_widget({
        "id": "preview-only", "title": _clean_text(title.strip()), "metric": metric,
        "dimension": dimension, "chart_type": chart, "filters": cleaned,
    }, 0)
    return {"status": "preview_only", "widget": widget, "persisted": False,
            "approval_workflow_connected": False, "sql_executed": False}


async def propose_chart_preview(
    question: str,
    *,
    proposer: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Ask an injected proposer for a spec; redact known PII patterns first.

    The redactor is heuristic, not a privacy guarantee. No tenant rows or
    credentials are supplied by this service. Model output is never treated as
    executable SQL and unknown fields are rejected, not silently dropped.
    """
    if not isinstance(question, str) or not question.strip() or len(question) > 1000 or not callable(proposer):
        raise BadRequestError("Question and proposer are required")
    request = {"question": _clean_text(question.strip()),
               "allowed_metrics": sorted(analytics_service.ALLOWED_METRICS),
               "allowed_dimensions": sorted(analytics_service.ALLOWED_GROUP_DIMENSIONS),
               "allowed_chart_types": sorted(custom_dashboard_service.ALLOWED_CHART_TYPES),
               "allowed_filters": sorted(_FILTER_KEYS)}
    return validate_chart_spec(await proposer(request))
