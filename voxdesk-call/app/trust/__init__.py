# File: app/trust/__init__.py — the trust layer package
"""Promise Ledger (P2), Caller Receipt + Truth Gate (P3), Truth Guard (P4).

Modules
-------
``promises``    detect what the agent promised (Bangla + English), track it
                against its due date, and escalate breaches through the alert
                rules that already exist.
``receipts``    build the caller-facing receipt, mint and verify the signed
                expiring public link, and turn a caller's correction into a
                regression case.
``truth_gate``  withhold an unsupported price/date/"booked" sentence before TTS,
                audited post-hoc for speech-to-speech audio, and the publish gate
                that refuses to publish while the gate is failing.
``payments``    bKash payment links by SMS, with "paid" set only by a verified
                provider callback. No PIN is ever collected, on voice or by text.
``claims``      what a sentence claims: money, percent, date/time, quantity,
                availability, and "done/booked/refunded", in Bangla or English.
``evidence``    the facts a turn may speak from, each with its provenance (tool
                result, approved KB chunk, business rule), per call.
``guard``       the Truth Guard: withholds an unsupported sentence between the
                LLM and TTS, and on the text channels, recording why.
``jobs``        durable handlers for PROMISE_EXTRACT, PROMISE_BREACH_SCAN and
                RECEIPT_SEND.
"""

from app.trust import (  # noqa: F401
    claims,
    evidence,
    guard,
    jobs,
    payments,
    promises,
    receipts,
    truth_gate,
)

__all__ = [
    "claims",
    "evidence",
    "guard",
    "jobs",
    "payments",
    "promises",
    "receipts",
    "truth_gate",
]
