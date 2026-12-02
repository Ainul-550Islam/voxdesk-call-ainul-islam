# Dialer CLI draft: endpoint mapping and safety review

This document is for source review, not an authorization, compliance, or
production-safety approval. The package remains private and incomplete.

## What the namespace actually calls

| CLI | Backend | Method | Important qualification |
|---|---|---|---|
| `ai-dialer batch list` | `/api/batch-calls` | GET | First page only; server may synchronize and commit state. |
| `ai-dialer batch get UUID` | `/api/batch-calls/{batch_id}` | GET | Server may synchronize and commit state. |
| `ai-dialer batch analytics UUID` | `/api/batch-calls/{batch_id}/analytics` | GET | Existing server semantics, not comprehensive AI Dialer analytics. |
| `ai-dialer batch contacts list UUID` | `/api/batch-calls/{batch_id}/recipients` | GET | First page only; may return PII. |
| `ai-dialer batch create` | `/api/batch-calls` | POST | Explicit confirmation; draft/unscheduled local guard. |
| `ai-dialer batch contacts add UUID` | `/api/batch-calls/{batch_id}/recipients` | POST | Explicit confirmation; no demonstrated server idempotency. |
| `ai-dialer policy get/precheck/pacing/abandonment/contacts/attempts UUID` | `/api/cc2/dialer/policies/{policy_id}` plus suffix | GET | Existing CC2 policy API, not AI Dialer campaign API; audit writes possible. |

Methods and paths have a static OpenAPI presence test and fake-HTTP tests. Only
two synthetic payloads were validated against local Pydantic request models;
no real HTTP route, authentication, RLS, provider or billing service was tested.

## Observed limitations in reconstructed source

- Batch lookup (`app/api/batch_call_routes.py::_get_batch`) and CC2 policy
  lookup (`app/contact_center_v2/policy.py::policy_for`) are tenant-scoped;
  these functions do not themselves enforce a credential's bound environment.
  Additional runtime controls may exist elsewhere; they were not proved here.
- The batch `_resolve_environment_id` helper accepts a tenant-owned explicit
  environment but can fall back to a default when an explicit ID is unavailable
  or outside the tenant. Do not assume an explicit environment was enforced.
- Known prior synthetic PostgreSQL route tests exposed concurrent batch-start
  admission and ambiguous remote-outcome problems. The CLI does not implement
  start, resume, launch, pause or cancel, and cannot block other API clients.
- `check_dnc=true` requests pre-screening; it is not a guarantee that an opt-out
  cannot arrive between screening and a call. Other clients can use the server's
  `check_dnc=false` option. Concurrent additions have duplicate/capacity races.
  Adding recipients to an active batch is not prevented by this CLI; don't use
  it on active batches. Client `skip_duplicates=true` is not a race-proof lock.
- Create's optional server idempotency lookup does not establish that a reused
  key matches every payload field. Add does not expose a tested idempotency key.
  Never blindly repeat ambiguous writes. Protect request files, responses and
  logs; only the current bearer credential receives CLI output redaction.
- No CSV import/export, page controls, full AI Dialer campaign commands or
  provider-side stop guarantee are included. Existing server `cancel` cannot
  be assumed to stop all already-sent or remote calls.

Before use: fix and test authorization and environment boundaries server-side;
resolve dispatch, DNC and unknown-outcome safety with database and provider
reconciliation; review permissions, consent, data handling and operations; run
real end-to-end tests against an authorized environment. The local flags and
`--dry-run` do not satisfy those requirements.
