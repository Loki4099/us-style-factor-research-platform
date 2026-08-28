import re
import unittest
from pathlib import Path

from style_rotation.persistence.base import SCHEMA_NAMES
from style_rotation.persistence.database import head_revisions, validate_reset_target

LOCAL_TEST_URL = (
    "postgresql+psycopg://style_rotation:style_rotation@localhost:55432/style_rotation_test"
)


class DatabaseFoundationUnitTests(unittest.TestCase):
    def test_schema_boundary_contains_v022_m1_domains(self) -> None:
        self.assertEqual(len(SCHEMA_NAMES), 15)
        self.assertEqual(
            set(SCHEMA_NAMES),
            {
                "catalog",
                "data",
                "processing",
                "factor",
                "signal",
                "model",
                "aggregation",
                "strategy",
                "defense",
                "experiment",
                "workspace",
                "product",
                "lineage",
                "ops",
                "compatibility",
            },
        )

    def test_clean_database_migration_has_one_v022_m1_head(self) -> None:
        self.assertEqual(
            head_revisions(LOCAL_TEST_URL),
            ("20260828_176_input_overlay_count",),
        )

    def test_all_revision_ids_fit_alembic_version_column(self) -> None:
        revision_pattern = re.compile(
            r'^revision(?:\s*:\s*str)?\s*=\s*["\']([^"\']+)',
            re.MULTILINE,
        )
        revisions = {
            path.name: match.group(1)
            for path in Path("migrations/versions").glob("*.py")
            if (match := revision_pattern.search(path.read_text(encoding="utf-8")))
        }

        self.assertTrue(revisions)
        self.assertEqual(
            {name: revision for name, revision in revisions.items() if len(revision) > 32},
            {},
        )

    def test_reset_requires_exact_local_project_database_confirmation(self) -> None:
        self.assertEqual(
            validate_reset_target(LOCAL_TEST_URL, "style_rotation_test", "test"),
            "style_rotation_test",
        )
        invalid_cases = (
            (LOCAL_TEST_URL, "wrong", "test"),
            (LOCAL_TEST_URL, "style_rotation_test", "production"),
            (
                "postgresql+psycopg://user:pass@remote.example/research",
                "research",
                "test",
            ),
            ("postgresql+psycopg://user:pass@localhost/postgres", "postgres", "test"),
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
