# MigratoryBird v0.24 database baseline

Alembic loads revisions only from `migrations/v024_versions`.  That location has
one root migration, `20260903_001_v024_baseline`; the retired v0.2-v0.23 DAG is
not an ancestor and can never be replayed into a v0.24 database.

The baseline creates only `catalog`, `data`, `lineage`, and `ops`.  PostgreSQL
contains identity, evidence, revision, quality, and activation metadata.  Large
canonical panels are immutable content-addressed Parquet objects referenced by
`data.dataset_revision_partition`.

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
