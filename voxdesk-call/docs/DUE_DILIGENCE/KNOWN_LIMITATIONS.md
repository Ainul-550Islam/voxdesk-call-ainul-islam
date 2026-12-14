# VoxDesk — Known limitations

Generated from docs/STATS.json and the artifact-scoped feature matrix.

- **Source files**: `1959` (`449,540` physical lines)
- **Registered FastAPI routes**: `1662`
- **Collected pytest nodes**: `8,163` (collection only)
- `1,413` passed JUnit test executions across separately dated artifacts; not a fresh full-population run.
- **Alembic migration head**: `0091_call_debug_pcap_metadata`

Methods, artifact dates/hashes and status totals: `docs/STATS.json`.
Current commands and blockers: `docs/REPO_STATUS.md` and `evidence/PART-1/REPORT.md`.

LIVE_FAKE = tested with fake providers. LIVE_PROVIDER requires an exact fresh real-provider artifact.
No formal compliance attestation, provider availability or completed sale gate is implied.

## Incomplete / unconfigured / partial features

| Matrix ID | Feature | Status | Limitation |
|---:|---|---|---|
| 3 | LLMs and speech-to-speech | API_ONLY | Multi-LLM circuit-breaker failover is LIVE; direct speech-to-speech (OpenAI Realtime / Gemini Live) is API_ONLY requiring live upstream WebSocket keys. |
| 13 | Cold/warm transfer + AI briefing to human | PARTIAL | PARTIAL: cold/warm transfer control and sanitized briefing exist; conference hold music and three-way bridging are unsupported in the execution path. No conference-transfer readiness claim. |
| 19 | Multi-carrier live media | NOT_CONFIGURED | Twilio live AI media streaming is LIVE; Telnyx/Vonage/SignalWire/SIP media streaming is NOT_CONFIGURED without carrier media bridge credentials. |
| 35 | HIPAA / SOC 2 Type II / GDPR / ISO 27001 | PLANNED | Technical safeguards (PII redaction, TTL retention purges, legal hold, two-party consent TwiML) are verified; third-party SOC 2/HIPAA/ISO attestation is PLANNED. |

Conference hold music and three-way bridging are unsupported (matrix #13 PARTIAL).
Empty-PostgreSQL upgrade proof: evidence/PART-1/empty-postgres-proof.json (when present); full-population reconciliation and sale-gate disposition: PART-1 report.
