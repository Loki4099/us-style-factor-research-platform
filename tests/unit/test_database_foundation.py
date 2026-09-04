import re
import unittest
from pathlib import Path

from style_rotation.persistence.base import SCHEMA_NAMES
from style_rotation.persistence.database import head_revisions, validate_reset_target
from style_rotation.persistence.v024_schema import V024_METADATA, v024_table_names

LOCAL_TEST_URL = (
    "postgresql+psycopg://style_rotation:style_rotation@localhost:55513/style_rotation_v024_test"
)


class DatabaseFoundationUnitTests(unittest.TestCase):
    def test_v024_baseline_creates_only_current_asset_data_metadata_schemas(self) -> None:
        self.assertEqual(SCHEMA_NAMES, ("catalog", "data", "lineage", "ops"))
        names = v024_table_names()
        self.assertEqual(len(names), 31)
        self.assertIn("data.qualified_import_snapshot", names)
        self.assertIn("data.source_snapshot", names)
        self.assertIn("data.dataset_revision", names)
        self.assertIn("data.dataset_contract_attestation", names)
        self.assertIn("data.dataset_object_locator", names)
        self.assertIn("data.asset_pool_head", names)
        self.assertIn("data.factor_series", names)
        self.assertIn("data.factor_series_revision", names)
        self.assertIn("data.factor_series_revision_input", names)
        self.assertIn("data.factor_series_head", names)
        self.assertFalse(any("v022" in name or "v023" in name for name in names))
        self.assertFalse(
            any(table.schema not in SCHEMA_NAMES for table in V024_METADATA.tables.values())
        )

    def test_clean_database_migration_has_one_v024_root_and_head(self) -> None:
        self.assertEqual(
            head_revisions(LOCAL_TEST_URL),
            ("20260904_003_wp42_factor_series",),
        )

    def test_only_v024_revision_ids_are_active_and_fit_alembic(self) -> None:
        revision_pattern = re.compile(
            r'^revision(?:\s*:\s*str)?\s*=\s*["\']([^"\']+)',
            re.MULTILINE,
        )
        revisions = {
            path.name: match.group(1)
            for path in Path("migrations/v024_versions").glob("*.py")
            if (match := revision_pattern.search(path.read_text(encoding="utf-8")))
        }
        self.assertEqual(
            revisions,
            {
                "20260903_001_v024_database_baseline.py": "20260903_001_v024_baseline",
                "20260904_002_wp41_dataset_reader.py": "20260904_002_wp41_reader",
                "20260904_003_wp42_factor_series.py": ("20260904_003_wp42_factor_series"),
            },
        )
        self.assertTrue(all(len(revision) <= 32 for revision in revisions.values()))

    def test_reset_requires_exact_local_project_database_confirmation(self) -> None:
        self.assertEqual(
            validate_reset_target(LOCAL_TEST_URL, "style_rotation_v024_test", "test"),
            "style_rotation_v024_test",
        )
        invalid_cases = (
            (LOCAL_TEST_URL, "wrong", "test"),
            (LOCAL_TEST_URL, "style_rotation_v024_test", "production"),
            (
                "postgresql+psycopg://user:pass@remote.example/research",
                "research",
                "test",
            ),
            ("postgresql+psycopg://user:pass@localhost/postgres", "postgres", "test"),
            (
                "postgresql+psycopg://style_rotation:style_rotation@localhost/style_rotation",
                "style_rotation",
                "local",
            ),
            ("postgresql+psycopg://user:pass@localhost/other", "other", "test"),
        )
        for database_url, confirmation, environment in invalid_cases:
            with (
                self.subTest(database_url=database_url, environment=environment),
                self.assertRaises(ValueError),
            ):
                validate_reset_target(database_url, confirmation, environment)


if __name__ == "__main__":
    unittest.main()
