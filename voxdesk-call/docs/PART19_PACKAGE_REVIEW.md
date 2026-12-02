# PART 19 — scope of the current package review

This review concerns the reconstructed source after numbered implementation
Parts 1–22. It is not a report about an independently supplied production tree.
The historical 0092–0095 migration files were not recovered: the files now
bearing those sequence numbers are reconstructed reconciliation migrations,
not the original history. The intended old width of `calls.from_number` and
`calls.to_number` could not be established; the model still declares 32. No
historical 0095_calls_number_width file or speculative width change has been invented.

The source graph has one Alembic head, `0096_lead_phone_e164`, and the recorded
stats and status page now reflect that graph. The prior unfiltered PostgreSQL
schema comparison in `docs/PART19_SCHEMA_DRIFT.md` was performed at 0095; it
is not proof of parity or a successful upgrade at 0096. The source graph check
does not connect to or change a database. Review backups, RLS, data, locks and
rolling-deployment order before considering migrations on an existing database.

The feature-matrix status counts were re-read from the checked-in matrix,
whose reference date is 2026-11-27. Historical source, route, collection and
JUnit counts were not re-measured; the original `generated_date` in the saved
stats is later than the session reference date, so it is not current evidence.
The execution environment clock also disagreed with the session date; this
partial refresh does not assert a measurement timestamp. No gate status is
promoted from these checks.

Before changes, `pytest tests/truth -q` could not load conftest because the
isolated environment lacked `pipecat` (exit 4), so an exhaustive list of truth
failures is unavailable. `make verify-truth` initially failed because Alembic
was absent; after installing Alembic it exposed the 0095/0096 head mismatch.
After the partial refresh, the package-integrity check passed, but
`make verify-truth` stopped at frontend/backend path verification because
`prometheus_client` was absent. Neither run is a truth-gate pass.

`python scripts/build_release.py --check` stopped because the generated
`build/docs-site/index.html` was missing. It is a documentation/evidence bundle,
not the source archive, and was not converted into one. The full dependency
install, complete truth suite, full archive verification, PostgreSQL head parity,
and sale gate were not performed. Historical RTO/RPO, test artifacts and live
provider evidence must not be represented as new results.
