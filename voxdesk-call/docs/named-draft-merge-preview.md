# Named draft merge preview

This is a read-only G-20 building block. The endpoint is
`POST /api/agents/{agent_id}/drafts/merge-preview`. `agent_id` is a UUID, and
both `ours_draft_id` and `theirs_draft_id` name **distinct existing rows** in
`agent_drafts` for that same tenant and agent. `base_version` names an existing
`agent_versions` row for that same tenant and agent. A bound machine environment
must equal the agent environment; an unbound context is scoped to its tenant.
Archived or deleted agents are not included. Authentication is the existing
`tenant:read` dependency; the handler and service add database predicates.

Example request:

```json
{"base_version": 1,
 "ours_draft_id": "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
 "theirs_draft_id": "dddddddd-dddd-4ddd-8ddd-dddddddddddd"}
```

The response contains the merged preview, conflicts with presence indicators,
`clean`, `persisted: false` and `preview_token`. The existing builder stores
`flow` inside the JSON configuration, so both merge in one path namespace.
Arrays, including flow nodes and edges, are atomic. Conflicts always remain
unresolved in the first preview; do not infer approval from `clean`. Use exact
returned conflict paths. Part 20 describes escaping of dots, percent and empty
keys and the distinction between null and absence.

To preview human selections, send the same IDs and base version with
`resolutions`, a mapping of conflict path to `ours` or `theirs`, and the exact
`expected_preview_token` from that preview. The server re-reads the inputs,
rejects changed inputs with 409, rejects unknown conflict paths with 400 and
keeps any unselected conflicts. A missing token for resolutions is 400; malformed
request fields are 422. The token is a plain content hash and identity fingerprint,
not a signature, secret, authorization credential, approval or write lock.

This code does **not** create or edit named drafts, establish ancestry, validate
flow semantics, persist the result, acquire a database snapshot or publish it.
The chosen base is not verified as an ancestor. Multiple SQL statements can see
concurrent changes under read-committed isolation; even a valid token cannot
prevent a later change. A subsequent write feature must separately recheck
inputs atomically and validate before saving. The original draft flow editor
uses `Agent.current_draft_config`, not these named draft rows; this preview does
not merge that working draft automatically. It does not implement tags,
promotion, weighted bindings or dashboard UI.

The response may contain prompt text, secrets or personal data already stored
in snapshots. Review whether `tenant:read` and environment rules are sufficiently
restrictive for your deployment; avoid logging request/response content. Tests
use minimal SQLite tables and overridden auth, not production RLS or JWT/RBAC.
No new response-size or snapshot-depth limit is added here.
