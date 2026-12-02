# Conductor investigation and chart preview — offline draft

This is a partial implementation of PART 33. It does not claim the PART 33
completion criterion. The two endpoints below are previews, not proposal or
approval operations. Neither adds a widget to a dashboard. They are not the
spec's `/investigate`, `/analytics/propose`, or `/analytics/{id}/add-to-dashboard`
contracts. Review and integrate the existing routes patch against the correct
baseline, then regenerate OpenAPI and clients before considering deployment.

## Investigation preview

`POST /api/v1/conductor/investigate-filter` accepts an `environment_id`, optional
`agent_id`, `start` (inclusive), `end` (exclusive), `intent`,
`disconnection_reason`, and `limit` (1–100). Both dates require timezones.
`intent` filters `Call.intent`; it is not a validated business outcome. The
requested business-outcome filter is not implemented. The reason filters
`Call.failure_reason`; it is not a proven provider disconnection taxonomy.

The route asks for call-read-all and Conductor access, checks that the active
requested environment belongs to the tenant, honors machine-credential
binding, resolves membership, and caps read permissions at the environment
role. This stricter draft rejects tenant custom grants that would expand the
environment role. The returned category counts and IDs cover a limited sample,
not the entire population. `truncated` says more matching rows were found.
Do not treat these counts or failure categories as a causal analysis.

The route never calls a model. The internal optional `summarizer` seam receives
call IDs and coarse failure categories only: IDs are still sensitive linkable
identifiers. The seam is not configured to use an external provider. Each model
claim must cite IDs within the selected set; selected IDs are rechecked against
tenant and environment and resolved using the existing evidence service.
Citation existence is not proof that a claim follows from the evidence. A model
can invent plausible interpretations or place sensitive material in its output.
The existing pattern redactor is heuristic; it does not guarantee removal of
all PII, secrets, or sensitive business information. Do not attach a provider
without a documented lawful basis, data-sharing policy, risk review, and
reliable controls. Calls can change between queries: no serializable snapshot,
concurrent revocation guarantee, or long-lived evidence provenance is provided.

## Chart preview

`POST /api/v1/conductor/analytics/preview` takes a submitted `spec` with `title`,
`metric`, `dimension`, `chart_type`, and optional `filters`. It validates known
metrics/dimensions/chart types using existing service allowlists, accepts only
selected typed filters, rejects unknown properties and never runs SQL. It only
returns a config with `persisted=false`; there is no dashboard or proposal write.
The internal `propose_chart_preview` accepts an injected async proposer and a
short question, but the HTTP route does not call it. Heuristic redaction of a
question is not a guarantee that model input is safe. No real model was tested.
No result authorizes or performs a database query.

## Remaining integration

A real implementation still needs a vetted NL provider integration, accurate
business outcome semantics, validated dashboard proposals with durable evidence,
human approval and add-to-dashboard enforcement, contextual attachments with
privacy and environment scope, UI, regenerated OpenAPI/CLI support, and the
PART 33 completion tests. Existing Conductor context code is not fixed here and
must not be assumed to isolate environments or redact arbitrary free text.
Read the delivery review for test coverage, authorization caveats and rollout
risks; this draft is not production security or provider verification.
