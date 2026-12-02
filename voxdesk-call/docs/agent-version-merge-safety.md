# Agent version merge preview: behavior and limits

This batch addresses the G-20 three-way merge correctness gap for the existing
published-snapshot preview. It does **not** implement draft persistence, tags,
atomic promotion, number weighting, SMS routing, or a dashboard merge UI.

Objects merge recursively; lists and scalar values are atomic. Parent deletion
or replacement against a nested edit produces a parent conflict. Different
simultaneous additions to a previously absent object can merge at distinct
keys. Each conflict stays in the list, including when a strategy selects a
preview value; only an explicit resolution removes it. `manual` retains the
base value, including absence. The server validates JSON, including finite
numbers and string-only object keys. Documents are copied, never mutated.

Paths preserve dotted notation for ordinary keys. Literal `%` becomes `%25`,
`.` becomes `%2E`, and an empty key is `%EMPTY`. Resolve using the exact path
returned by the server, not by constructing paths. Conflict fields
`base_present`, `ours_present`, and `theirs_present` distinguish missing values
from JSON null. Existing `base`, `ours`, and `theirs` fields remain for
compatibility. `resolutions_applied` now includes only actual conflict paths.

`merge_snapshots` attaches `document` to conflicts (config or flow); the legacy
flow prefix remains and may overlap a config path. It is not connected to the
published-version HTTP endpoint, which merges one config snapshot only. Do not
use the combined helper's paths alone as globally unique identifiers.

This change does not validate that three versions share a real common ancestor,
or check the semantic validity of a merged flow. A clean result is a structural
preview, not permission to persist or publish. Authorization, environment scope,
concurrent modification, prompt/secret exposure, client handling of escaped
paths, real route behavior and full regression suite require separate review.

`auto_resolved` is informational: paths may identify a whole unchanged-side
subtree instead of individual leaves. Equality uses canonical JSON text, so
`1` and `1.0` are different representations. Clients must not infer approval
from that list. The route accepts the existing `ours` and `theirs` preview
strategies but still reports each conflict until explicitly resolved. Output
may contain sensitive snapshot values; apply the existing access and logging
controls. No new size/depth quotas are introduced in this batch.
