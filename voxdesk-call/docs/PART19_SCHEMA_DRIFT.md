# PART 19: PostgreSQL migration / model comparison

**Historical comparison only:** this checkout now has source head `0096_lead_phone_e164`; the earlier comparison below ended at `0095_model_declared_fks` and does not establish parity at the newer head. No new full PostgreSQL comparison is claimed here.

On 2026-11-27 a new, empty, disposable PostgreSQL 17 database was migrated
through `0095_model_declared_fks`. The unfiltered Alembic `compare_metadata`
returned **no differences** for 357 registered metadata tables. The
reproducible test is `tests/test_models_match_migrations.py`. A separate
comparison on a previously migrated disposable database is captured in
`reports/PART_19_SCHEMA_DIFF.txt`. SQLAlchemy 2.0.36 and Alembic 1.14.0 were
used. This comparison does not check every database property, all runtime
behaviour, cross-tenant integrity, or production data.

The historical revisions 0092–0095 were not found. The current 0092–0095 are
newly authored reconciliation migrations, not recovered historical files.
They retain legacy columns, align nullability, add model-declared indexes and
foreign keys, and have PostgreSQL migration tests. The operator must review
existing data and plan backup and maintenance before applying them to an
existing deployment. They take exclusive table locks, reject incompatible data
or objects, and require permission to check all rows including RLS-protected
rows. Re-entering reconstructed 0092 is a no-op only when every target column is
already NOT NULL; missing or mixed states fail closed. Before downgrade, review
manual schema changes: matching pre-existing constraints cannot be attributed to
this revision from schema state alone. Foreign keys are single-column constraints and do not by themselves
establish tenant isolation. An intended historical call-number width could not
be confirmed; no unsupported historical intent is claimed.

To repeat, use a **new, empty, disposable PostgreSQL database whose name ends
in `_test`**, install the pinned dependencies, set
`VOXDESK_MIGRATION_TEST_DATABASE_URL` to its `postgresql+asyncpg` URL, and run:

```sh
python -m pytest tests/test_models_match_migrations.py -q
```

The test creates schema objects and refuses a database that already has tables.
It does not remove those objects. Never point it at production. A role that
cannot inspect all RLS-protected data will fail closed during migration.
