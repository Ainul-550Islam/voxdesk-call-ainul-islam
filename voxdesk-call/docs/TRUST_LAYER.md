# Trust layer: promises, receipts, truth gate and bKash payments

The trust layer is the part of VoxDesk that keeps the agent honest after the call
ends: what it promised, what it told the caller, what the caller was charged, and
what happens when any of those three turn out to be wrong.

Everything here is first-party. No provider run is required to exercise it, and
nothing in this layer silently degrades: when a dependency (bKash credentials, a
receipt base URL) is missing the service raises or fails closed with a structured
error instead of pretending the work happened.

## What is stored

| Table | Rows are | Written by |
| --- | --- | --- |
| `call_promises` | one promise extracted from a finished call ("I will call you back tomorrow at 11") | `app/trust/promises.py` |
| `call_receipts` | the caller-facing summary of one call, with a hashed public token | `app/trust/receipts.py` |
| `receipt_corrections` | a claimed mistake in a receipt, and the operator decision on it | `app/api/trust_routes.py` |
| `claim_checks` | every sentence the guard blocked, replaced or passed after the fact | `app/trust/truth_gate.py` |
| `payment_intents` | one bKash checkout attempt, its verification trail and outcome | `app/trust/payments.py` |

Migrations: `0098_call_promises`, `0099_call_receipts`, `0100_claim_checks`,
`0101_payment_intents`, chained from `0097_knowledge_source_sync`. Every table is
tenant-scoped with `tenant_id NOT NULL`, indexed for the per-tenant scan, and
protected by the same row-level-security policy pattern as the rest of the schema.

## Endpoints

Authenticated operator API (`app/api/trust_routes.py`):

- `POST /api/trust/calls/{call_id}/promises/extract` — run extraction over a finished call's turns.
- `GET  /api/trust/promises` — the ledger, filterable by status and due window.
- `POST /api/trust/calls/{call_id}/receipt` — mint a receipt (publishes through the truth gate).
- `POST /api/trust/claim-checks/preview` — dry-run the guard over an arbitrary sentence.
- `POST /api/trust/disputes` / `POST /api/trust/disputes/{id}/resolve` — correction loop.

Caller-facing, unauthenticated, token in the path (`app/api/public_receipt_routes.py`):

- `GET /r/{token}` — the receipt. Unknown, expired and revoked tokens all answer 404
  with the same body, so the endpoint cannot be used to probe for token existence.

Provider callback (`app/api/payment_webhook_routes.py`):

- `POST /api/webhooks/bkash` — bKash's post-checkout callback. It is treated as
  advisory: the intent is moved to `paid` only after an `execute`/`query` round
  trip returns `transactionStatus == "Completed"` with a `trxID` and a matching
  amount.

## Jobs

Three registered job types continue the work outside the request cycle:
promise scanning (marks overdue promises breached and feeds the
`promise_breaches` alert metric), receipt delivery, and payment reconciliation for
intents left in `created`/`executed` after a callback was lost.

## Configuration

All optional; see `.env.example`.

| Variable | Effect when absent |
| --- | --- |
| `BKASH_BASE_URL` | payment creation raises `PaymentConfigurationError` |
| `BKASH_APP_KEY`, `BKASH_APP_SECRET`, `BKASH_USERNAME`, `BKASH_PASSWORD` | same |
| `BKASH_CALLBACK_URL` | same |
| `PUBLIC_RECEIPT_BASE_URL` | receipt links are returned without a host and delivery fails closed |

`BKASH_BASE_URL` goes through the outbound-URL guard, so a value pointing at
loopback, a private range or a link-local address is refused before any socket is
opened. The token grant is cached until shortly before `expires_in`; re-granting on
every request is what gets sandbox integrations rate-limited.

## Invariants the tests enforce

- The receipt token is stored only as `sha256(token)`; the raw token exists in the
  response and in the SMS, never in the database or the logs.
- Links expire after 7 days and can be revoked; an override of the truth gate needs
  both an actor and a reason, and writes an audit row.
- The guard blocks credential requests (PIN, OTP, password, full card data)
  absolutely, with no override path, and the same guard runs on outbound payment
  SMS.
- A price or a booking claim with no approved source is blocked before it is spoken
  and before a script is published; the fallback sentence is language-matched and
  invents no value.
- `paid` requires provider `Completed` + `trxID` + amount match. Amount mismatch
  lands on `amount_mismatch` and does not settle the promise. Repeated callbacks
  are idempotent.
- Sentences recorded after the fact (speech-to-speech audio) are stored with
  `mode="posthoc"` and `blocked=False`: they are audited, never claimed as blocked.

## Evidence

- Tests: `tests/trust/test_promises.py`, `test_receipts.py`, `test_truth_gate.py`,
  `test_payments.py`, `test_wiring.py`, `test_corrections_regression.py`, plus the
  replay corpus `tests/trust/fixtures/correction_corpus.json`.
- Feature matrix rows 44–47 in `docs/SALES/FEATURE_MATRIX_VERIFIED.md`. Rows 44–46
  are `LIVE` on fake-provider evidence; row 47 is `API_ONLY` because no live bKash
  transaction has been run against the sandbox or production endpoints.
- Accepting a correction in the app mints a named regression case; run
  `python scripts/trust_export_corrections.py` to append it to the corpus.

## Known gaps

- No live bKash call has been made from this repository (no merchant credentials),
  so the provider half of row 47 is unverified by construction.
- The migrations are verified by SQL render, single-head and model/schema parity
  checks; they have not been applied to a live PostgreSQL instance here.
- The call-simulation WER / noise-floor layer is not part of this document.
