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
        self.assertEqual(SCHEMA_NAMES, ("catalog", "data", "lineage", "product", "ops"))
        names = v024_table_names()
        self.assertEqual(len(names), 42)
        self.assertIn("catalog.asset_information", names)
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
        self.assertIn("product.product_definition", names)
        self.assertIn("product.product_version", names)
        self.assertIn("product.research_evidence", names)
        self.assertIn("product.research_evidence_partition", names)
        self.assertIn("product.deployment", names)
        self.assertIn("product.model_state", names)
        self.assertIn("product.recommendation", names)
        self.assertIn("product.recommendation_member", names)
        self.assertIn("product.recommendation_head", names)
        self.assertIn("ops.product_run", names)
        self.assertFalse(any("v022" in name or "v023" in name for name in names))
        self.assertFalse(
            any(table.schema not in SCHEMA_NAMES for table in V024_METADATA.tables.values())
        )

    def test_clean_database_migration_has_one_v024_root_and_head(self) -> None:
        self.assertEqual(
            head_revisions(LOCAL_TEST_URL),
            ("20260909_017_release_freeze",),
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
                "20260907_004_research_asset_state.py": ("20260907_004_asset_state"),
                "20260907_005_asset_runtime_coordinate.py": ("20260907_005_asset_runtime"),
                "20260907_006_cn_environment.py": ("20260907_006_cn_environment"),
                "20260907_007_market_neutral_result_contract.py": ("20260907_007_market_result"),
                "20260907_008_cn_etf_production.py": ("20260907_008_cn_etf_production"),
                "20260908_009_contract_freeze.py": ("20260908_009_contract_freeze"),
                "20260908_010_product_contract.py": ("20260908_010_product_contract"),
                "20260908_011_product_persistence.py": (
                    "20260908_011_product_persistence"
                ),
                "20260908_012_env_routing.py": "20260908_012_env_routing",
                "20260908_013_model_candidate_presets.py": "20260908_013_model_presets",
                "20260908_014_lifecycle_aliases.py": "20260908_014_lifecycle_alias",
                "20260909_015_asset_information.py": "20260909_015_asset_information",
                "20260909_016_factor_asset_neutrality.py": (
                    "20260909_016_factor_neutrality"
                ),
                "20260909_017_final_contract_freeze.py": (
                    "20260909_017_release_freeze"
                ),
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
