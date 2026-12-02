# Declared-gap disclosure review

The declared-gap scanner searches line-by-line under `app/`. Part 22 adds a
sixth pattern for a same-line positional `HTTPException(501, ...)`. It is a
lexical report, not a Python parser: multiline calls, aliases, other status
constructions and gaps without those exact phrases may be missed; comments and
strings can also match. Exit 0 means every match found in this limited scan has
a review marker or allowlist entry, **not** that all capabilities work.

This batch reviews the current 74 findings in `KNOWN_LIMITATIONS.md` with
specific context, including conditional refusals and commentary/exception
handlers that are not standalone feature gaps. It does not implement any missing
provider capability or verify a live provider. The source lines themselves are
not reproduced in the default scanner report. `--include-source` and the
Python scanner API can expose sensitive text; use them only in a trusted local
environment, and do not publish raw output without review.

The marker ID binds path, line, rule and exact source line. Moving or changing
code requires a fresh review; two different rules on one line require two
records. Regenerating the diligence document preserves reviewed marker lines,
but cannot create a marker for a new finding. The scanner should fail until a
person understands that finding and writes an accurate explanation in the
limitations document. Never bulk-approve new matches just to pass a gate.

Run `python scripts/scan_declared_gaps.py --root .` and inspect the JSON and
exit code: 0 documented within scanner scope, 1 unlisted findings, 2 incomplete
scan or invalid inputs. The findings table is a snapshot and can go stale;
rerun after source changes. Repository statistics and historical evidence in the
diligence document are not refreshed or independently verified by this batch.
Do not interpret scanner success as G0–G9 completion, sale readiness, carrier
proof, legal compliance, or a full security assessment.

`app/telephony/web_transport.py` has had a stale docstring corrected from 501 to
503 for the missing optional WebRTC dependency; the audio integration remains
signalling-only and is not enabled by this correction. Apply the entire batch
on Parts 1–21, because the reviewed fingerprints are source-specific.
