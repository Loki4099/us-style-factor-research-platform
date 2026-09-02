import json
import tomllib
import unittest
from pathlib import Path

import style_rotation
from style_rotation.architecture import DOMAIN_BOUNDARIES, validate_domain_boundaries
from style_rotation.config.current_release import (
    current_release_manifest,
    validate_current_release_repository,
)


class ArchitectureTests(unittest.TestCase):
    def test_eleven_domain_boundaries_are_unique_and_acyclic(self) -> None:
        validate_domain_boundaries()
        self.assertEqual(len(DOMAIN_BOUNDARIES), 11)
        self.assertEqual(len({item.key for item in DOMAIN_BOUNDARIES}), 11)

    def test_expected_research_chain_dependencies_are_explicit(self) -> None:
        by_key = {item.key: item for item in DOMAIN_BOUNDARIES}
        self.assertIn("factor", by_key["signal"].upstream)
        self.assertIn("signal", by_key["model"].upstream)
        self.assertIn("model", by_key["strategy"].upstream)
        self.assertIn("strategy", by_key["experiment"].upstream)
        self.assertIn("strategy", by_key["workspace"].upstream)
        self.assertIn("experiment", by_key["product"].upstream)
        self.assertIn("workspace", by_key["product"].upstream)

    def test_package_and_project_versions_match(self) -> None:
        project_root = Path(__file__).resolve().parents[2]
        with (project_root / "pyproject.toml").open("rb") as handle:
            pyproject = tomllib.load(handle)
        self.assertEqual(style_rotation.__version__, "0.23.0")
        self.assertEqual(pyproject["project"]["version"], style_rotation.__version__)

    def test_current_release_manifest_is_the_validated_version_source(self) -> None:
        project_root = Path(__file__).resolve().parents[2]
        manifest = current_release_manifest()
        validate_current_release_repository(project_root)
        self.assertEqual(manifest.system_version, style_rotation.__version__)
        self.assertEqual(manifest.runtime_catalog.catalog_version, "0.22.25")
        self.assertEqual(manifest.factor_library.active_definition_count, 216)
        self.assertEqual(manifest.workspace_compatibility_epoch, "v0.23-current-runtime-1")
        self.assertIsNotNone(manifest.active_instance_started_at.tzinfo)

    def test_current_strategy_catalog_uses_version_neutral_topk_runtime(self) -> None:
        project_root = Path(__file__).resolve().parents[2]
        document = json.loads(
            (
                project_root
                / "v0.23/catalogs/current/strategies/cross_section.v0.22.3.json"
            ).read_text(encoding="utf-8")
        )
        self.assertEqual(
            {item["implementation_key"] for item in document["strategies"]},
            {"style_rotation.strategy.cross_section_topk"},
        )
        self.assertEqual(
            {item["version_number"] for item in document["strategies"]},
            {2, 3},
        )

    def test_product_ui_and_api_expose_one_current_code_lane(self) -> None:
        project_root = Path(__file__).resolve().parents[2]
        application = (project_root / "src/style_rotation/api/app.py").read_text(
            encoding="utf-8"
        )
        client = (project_root / "frontend/src/api/client.ts").read_text(
            encoding="utf-8"
        )
        forbidden = (
            '"/api/v2/products"',
            '"/api/v2/products/{enrollment_id}"',
            '"/api/v2/current/experiments/{evidence_id}/promote"',
            '"/api/v2/current/product-candidates/{execution_version_id}/enroll"',
            '"/api/v2/experiments/results/{artifact_id}/promote"',
        )
        for route in forbidden:
            self.assertNotIn(route, application)
        self.assertNotIn("/api/v2/products", client)
        self.assertNotIn("/api/v2/current/product-candidates", client)
        self.assertIn(
            "/api/v2/current/experiment-results/", client
        )
        self.assertIn("/promote-and-enroll", client)


if __name__ == "__main__":
    unittest.main()
