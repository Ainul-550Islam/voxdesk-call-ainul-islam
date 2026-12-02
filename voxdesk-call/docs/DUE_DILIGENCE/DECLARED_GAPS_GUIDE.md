# Declared-gap scanner and offline evidence labels

This is a conservative engineering draft for PART 35 G-21, not a complete
inventory of missing features or a proof of readiness. The generated known
limitations document may contain historical statistics and evidence; consult
its reference date, status, and underlying source. A completed ZIP is not a
passing sale gate or an attestation.

## Scanner

Run `python scripts/scan_declared_gaps.py` at the repository root. It scans
UTF-8 files beneath `app/`, looking for selected line-based lexical patterns:
`UNSUPPORTED_CAPABILITY`, `status_code=501`, `HTTP_501`,
`NotImplementedError`, and `not implemented`. It checks exact finding IDs
against manually explained `<!-- declared-gap:SHA256 -->` lines in
`docs/DUE_DILIGENCE/KNOWN_LIMITATIONS.md` and explicit exceptions in
`scripts/declared_gaps_allowlist.json`.

- Exit 0: every match has an exact documented or allowlisted record; this is
  not proof that a capability works or that there are no other gaps.
- Exit 1: at least one match is unlisted. `make verify-sale` now runs this
  check and stops on that exit, after the existing `verify-package` prerequisite.
- Exit 2: invalid or missing inputs, unreadable files, symlinks or incomplete
  traversal. Fix the inputs; do not turn an incomplete scan into a pass.

The default CLI output excludes source lines; `--include-source` reveals them
for local review and may expose credentials or private data. The Python API
`collect_report` returns source lines, so callers must not publish it unfiltered.
Finding IDs bind path, line number, rule and exact text: moving a line requires
review again. A new identical match on a different line is a new finding.
Comments, abstract methods and intentional fail-closed code can match; reviewers
must distinguish false positives, non-capabilities, and actual gaps. Patterns
are line-based and miss obfuscated, dynamically constructed, multi-line or
otherwise unexpressed limitations. A clean scan is not a complete code audit.

To document a finding, inspect the source and add its marker plus a meaningful,
accurate explanation on the same line of `KNOWN_LIMITATIONS.md`. Add an
allowlist exception only for a consciously reviewed non-gap; an allowlist entry
is not a buyer disclosure. Do not bulk-approve findings to make a gate green.
The pack generator preserves existing manual marker lines, reports every finding
without source text, and does **not** approve new findings. It fails before
rewriting the limitations file if scanner input is missing or malformed.
Generation can still create a pack with unlisted findings; inspect the report and
`declared_gap_scan` output. The separate sale gate fails on unlisted findings.
Concurrent source edits during scans and writes are not fenced.

## Matrix

Passing offline evidence renders `LIVE (offline)` rather than `LIVE` when the
granted tier is `LIVE_FAKE`. An unqualified `LIVE` requires the generator's
`LIVE_PROVIDER` evidence tier; it is still only as reliable as the input
artifacts and exact claimed capability. Missing, stale or future-dated test
records downgrade the display. The pack parser preserves the offline label and
excludes it from unqualified `LIVE` listing highlights. Regenerate the matrix
against fresh, correctly dated evidence and review all other marketing material;
this change cannot correct claims outside the modified generator.

The included generated snapshot uses a fixed 2026-11-27 reference date and
historical artifacts, not a newly run full test suite or provider validation.
Artifacts later than that date are downgraded as future-dated. Evidence ages,
counts and scan results change; regenerate for the target checkout before use.
