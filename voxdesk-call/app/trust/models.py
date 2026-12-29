# File: app/trust/models.py — the trust tables, re-exported for the spec path
"""Trust tables.

The tables are declared once, in :mod:`app.db.trust_models`, next to the other
schema modules that ``alembic/env.py`` imports for metadata. This module exists
so the spec path resolves: a second ``class CallPromise(Base)`` here would be a
second mapping for one table and would fail at import time with
``Table 'call_promises' is already defined``.
"""

from app.db.trust_models import (
    CLAIM_MODES,
    CLAIM_VERDICTS,
    CORRECTION_STATUSES,
    CallPromise,
    CallReceipt,
    ClaimCheck,
    PROMISE_CATEGORIES,
    PROMISE_STATUSES,
    RECEIPT_GATE_STATUSES,
    RECEIPT_STATUSES,
    ReceiptCorrection,
)

__all__ = [
    "CLAIM_MODES",
    "CLAIM_VERDICTS",
    "CORRECTION_STATUSES",
    "CallPromise",
    "CallReceipt",
    "ClaimCheck",
    "PROMISE_CATEGORIES",
    "PROMISE_STATUSES",
    "RECEIPT_GATE_STATUSES",
    "RECEIPT_STATUSES",
    "ReceiptCorrection",
]
