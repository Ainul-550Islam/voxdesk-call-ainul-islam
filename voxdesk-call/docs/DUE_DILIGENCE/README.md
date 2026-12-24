# VoxDesk — Due-diligence evidence index

The single current numeric baseline is [docs/STATS.json](../STATS.json), including methods and artifact provenance.
Current execution status: [docs/REPO_STATUS.md](../REPO_STATUS.md).

- [Test evidence by artifact](TEST_REPORT.md)
- [Known limitations](KNOWN_LIMITATIONS.md)
- [Repository history](GIT_HISTORY.md)
- [Feature matrix](../SALES/FEATURE_MATRIX_VERIFIED.md)
- [Artifact-scoped listing](../SALES/LISTING_COPY.md)
- [Dated vendor comparison](../SALES/COMPETITIVE_COMPARISON.md)
- Alembic migration head: `0096_lead_phone_e164` (source graph only; the historical PostgreSQL schema comparison in [PART19_SCHEMA_DRIFT.md](../PART19_SCHEMA_DRIFT.md) covered an earlier revision, not this newer head).
LIVE_FAKE = tested with fake providers. LIVE_PROVIDER requires an explicit live artifact.
No complete sale-gate pass or finished distribution pack is claimed by this index.
Generate a distribution only after the recorded blockers are resolved and make verify-sale passes.
