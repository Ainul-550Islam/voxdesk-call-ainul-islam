# VoxDesk vs. Retell AI — source-scoped comparison (2026-12-02)

This replaces the October vendor snapshot and its unsupported blanket parity claims.
Retell entries below are **Vendor claims**, observed on public pages on 2026-12-02,
not independent provider tests. The reproducible source register, excerpts and failed
fetches are in [CL-02 vendor sources](../../evidence/PART-1/CL-02-vendor-sources.md).

VoxDesk execution claims come only from the current
[feature matrix](FEATURE_MATRIX_VERIFIED.md) and its exact artifacts/dates.
LIVE_FAKE = tested with fake providers. LIVE_PROVIDER = tested with a live provider,
with its artifact cited. NOT_RUN = no qualifying execution artifact. BLOCKED = needs
input outside the repository. A vendor feature description does not establish parity.

## Public pricing observations — not a quote or total-cost comparison

Source S1: https://www.retellai.com/pricing (accessed 2026-12-02).

| Item | Retell public-page Vendor claim |
|---|---|
| Headline voice-agent range | $0.07–$0.31/minute |
| Headline chat-agent starting rate | $0.002+/message |
| Voice infrastructure component | $0.055/minute |
| Retell platform-voice TTS component | $0.015/minute |
| Safety guardrails add-on | +$0.005/minute |
| Knowledge-base usage add-on | +$0.005/minute |
| PII removal add-on | +$0.01/minute |
| AI quality assurance | $0.10/minute; first 100 minutes free |
| Batch-call add-on | +$0.005/dial |
| Branded-call add-on | +$0.10/outbound call |
| Concurrency | 20 included; additional concurrency listed at $8/concurrency/month |

The estimator varies by model, voice, country, carrier and add-ons. Component prices
are not all-in prices. S1 also lists speech-to-speech component pricing and custom
enterprise pricing. Confirm current contractual terms directly; no VoxDesk cost-saving
percentage is asserted.

## Feature observations and VoxDesk evidence boundaries

| Area | Retell Vendor claim and source | VoxDesk comparison boundary |
|---|---|---|
| Agent construction | Single-prompt or node-based conversation flows; function, subagent, logic and end nodes. S2/S3 | Matrix #8. No assertion that node/runtime behavior is equivalent. |
| Transfers | Cold, warm and agentic warm transfer; private whisper, optional three-way message and hold music. Phone calls, not web calls; carrier restrictions apply. S4 | Matrix #13 is PARTIAL: conference hold music and three-way bridging remain unsupported. Not parity. |
| IVR / voicemail | Introduction advertises IVR navigation and voicemail detection. S2 | Matrix #15/#17; provider readiness requires exact live artifacts, not a fake-provider test alone. |
| Knowledge base / integrations | Introduction lists knowledge bases, CRM/helpdesk/calendar integrations. S2 | Matrix #24/#33/#34; account/provider-specific coverage is not inferred. |
| Post-call analysis / copilot | Introduction describes post-call extraction and Conductor. S2 | Matrix #26/#32; no comparative accuracy claim. |
| Testing / A/B | Introduction describes simulation tests and A/B splitting. S2 | Matrix #28/#29; no shared benchmark was run. |
| Telephony / web | Introduction describes SIP trunking, managed numbers, web calls and widget. S2 | Matrix #18/#19/#22; non-Twilio media readiness is not implied. |
| Monitoring / analytics | Introduction describes live monitoring and custom analytics. S2 | Matrix #30/#31; no equivalence or scale assertion. |
| SSO / RBAC | Enterprise pricing lists custom SSO, RBAC and custom contractual terms. S1 | Matrix #36; deployment-specific configuration and evidence required. No audit attestation claimed. |
| Guardrails (related comparison row 10) | Pricing lists +$0.005/minute. S1. Detailed behavior page was not retrieved. | Matrix #43 points to fixture-eval evidence. Passing a fixed eval set does not establish equal protection to Retell or protection against every attack. |
| Colloquial rewrite (related comparison row 9) | NOT_RUN: no detailed vendor rewrite specification was retrieved in this refresh. | Matrix #42 points to protected-fact/50 ms budget tests. No vendor-parity claim. |

S2: https://docs.retellai.com/general/introduction  
S3: https://docs.retellai.com/build/conversation-flow/overview  
S4: https://docs.retellai.com/build/conversation-flow/call-transfer-node

All sources above were accessed 2026-12-02. Other October row-level assertions,
release-date claims, exact language/provider counts, latency superiority and certification
comparisons are withdrawn rather than silently re-dated. NOT_RUN applies to any
vendor detail not supported by this source register. This is a narrower sourced comparison,
not an exhaustive vendor feature audit. Procurement and legal reviews remain separate.
