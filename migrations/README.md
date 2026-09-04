# MigratoryBird v0.24 database baseline

Alembic loads revisions only from `migrations/v024_versions`.  That location has
one root migration, `20260903_001_v024_baseline`; the retired v0.2-v0.23 DAG is
not an ancestor and can never be replayed into a v0.24 database. WP4.1 adds the
forward-only `20260904_003_wp42_factor_series` head; this is an in-version schema evolution,
not a second baseline.

The baseline creates only `catalog`, `data`, `lineage`, and `ops`.  PostgreSQL
contains identity, evidence, revision, quality, and activation metadata.  Large
canonical panels are immutable content-addressed Parquet objects referenced by
`data.dataset_revision_partition`.

WP4.1 adds `data.dataset_contract_attestation` and `data.dataset_object_locator`.
WP4.2 adds one independently reusable identity lane per Factor definition:
`data.factor_series`, `data.factor_series_revision`,
`data.factor_series_revision_input`, and `data.factor_series_head`.
The first proves that an unchanged historical Dataset definition conforms to the
current Data Contract component without rewriting its original release hash. The
second replaces repeated filesystem-wide manifest searches with one verified,
root-relative object location. Date/subject partition indexes support bounded reads.

Activate the additive WP4.1 schema and attest the existing definitions without
rewriting market data:

```powershell
.venv\Scripts\python.exe scripts\activate_wp41_dataset_reader.py
```

Historical research data enters through `data.qualified_import_snapshot` after
manual review and reconciliation.  New provider responses enter through
`data.source_snapshot`.  They may feed the same immutable Dataset revision, but
the reviewed import is never represented as exact provider Raw or provider PIT.

Use a separate project-scoped database for migration checks:

```powershell
$env:STYLE_ROTATION_DATABASE_URL = `
  "postgresql+psycopg://style_rotation:style_rotation@localhost:5432/style_rotation_v024_test"
style-rotation db reset --confirm-database style_rotation_v024_test
```

Reset remains restricted to a local/test environment, a project-scoped database
name, and an exact confirmation.  Never point it at the retained v0.23 source
database while its reviewed history is still being exported.
