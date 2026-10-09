from __future__ import annotations

import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "src" / "style_rotation"

RETIRED_PACKAGE_PREFIXES = (
    "style_rotation.backtest",
    "style_rotation.contracts",
    "style_rotation.factors",
    "style_rotation.signals",
)
RETIRED_MODULES = {
    "style_rotation.catalog.contracts",
    "style_rotation.catalog.publication",
    "style_rotation.catalog.runtime",
    "style_rotation.catalog.runtime_contracts",
    "style_rotation.catalog.scope",
    "style_rotation.catalog.asset_seed",
    "style_rotation.catalog.asset_registry",
    "style_rotation.catalog.asset_repository",
    "style_rotation.catalog.dynamic_universe",
    "style_rotation.catalog.models",
    "style_rotation.catalog.versioning",
    "style_rotation.cli.web",
    "style_rotation.core.runtime_errors",
    "style_rotation.cli.backtest_update",
    "style_rotation.cli.data_update",
    "style_rotation.cli.factor_update",
    "style_rotation.cli.metrics_update",
    "style_rotation.cli.pipeline_update",
    "style_rotation.cli.signal_update",
    "style_rotation.data.cleaning",
    "style_rotation.data.acquisition",
    "style_rotation.data.bundle",
    "style_rotation.data.canonical",
    "style_rotation.data.etf.quality",
    "style_rotation.data.forward_return_calculator",
    "style_rotation.data.forward_return_engine",
    "style_rotation.data.forward_return_types",
    "style_rotation.data.models",
    "style_rotation.data.pipeline",
    "style_rotation.data.providers.base",
    "style_rotation.data.providers.fred",
    "style_rotation.data.repository",
    "style_rotation.data.service",
    "style_rotation.data.refresh.status",
    "style_rotation.data.types",
    "style_rotation.data.forward_return_contracts",
    "style_rotation.data.forward_return_publication",
    "style_rotation.factor.contracts",
    "style_rotation.factor.calculator",
    "style_rotation.factor.context_input_audit",
    "style_rotation.factor.payload_adapter",
    "style_rotation.factor.service",
    "style_rotation.metrics.contracts",
    "style_rotation.metrics.calculator",
    "style_rotation.metrics.types",
    "style_rotation.metrics.repository",
    "style_rotation.metrics.service",
    "style_rotation.model.contracts",
    "style_rotation.model.service",
    "style_rotation.persistence.models",
    "style_rotation.cli.v022_frozen_sp500_registry",
    "style_rotation.cli.v022_frozen_sp500_smoke",
    "style_rotation.runtime.frozen_sp500_registry",
    "style_rotation.runtime.green_baseline_registry",
    "style_rotation.signal.contracts",
    "style_rotation.signal.calculator",
    "style_rotation.signal.service",
    "style_rotation.strategy.contracts",
    "style_rotation.strategy.service",
    "style_rotation.workspace.catalog",
}

LEGACY_CONTRACT_GLOBS = (
    "v0.2/catalogs/**/*.json",
    "v0.2/openapi*.json",
    "v0.21/catalogs/**/*.json",
    "v0.22/catalogs/**/*.json",
    "v0.22/contract-decisions*.json",
    "v0.22/freeze-manifest*.json",
    "v0.22/m0/*policy*.json",
    "v0.22/m4/*migration-registry*.json",
    "v0.22/m5/*migration-registry*.json",
    "v0.23/catalogs/**/*.json",
    "v0.23/contracts/**/*.json",
    "v0.23/manifests/**/*.json",
    "v0.23/policies/**/*.json",
)

RETIRED_CONTRACT_PROGRAMS = (
    "scripts/publish_v022_green_baseline_registry.py",
    "scripts/publish_v022_green_research_bundle.py",
    "scripts/v022_m0_baseline.py",
    "scripts/v022_m4_parity.py",
    "scripts/v022_m4_registry.py",
    "scripts/v022_m5_model_parity.py",
    "scripts/v022_m5_registry.py",
    "scripts/v022_m5_strategy_product_parity.py",
    "scripts/v022_m5_strategy_product_registry.py",
    "src/style_rotation/catalog/bootstrap.py",
    "src/style_rotation/catalog/contracts.py",
    "src/style_rotation/catalog/publication.py",
    "src/style_rotation/catalog/runtime.py",
    "src/style_rotation/catalog/runtime_contracts.py",
    "src/style_rotation/catalog/scope.py",
    "src/style_rotation/catalog/asset_seed.py",
    "src/style_rotation/catalog/asset_registry.py",
    "src/style_rotation/cli/v022_catalog.py",
    "src/style_rotation/cli/v022_frozen_sp500_registry.py",
    "src/style_rotation/cli/v022_frozen_sp500_smoke.py",
    "src/style_rotation/compatibility/v021_baseline.py",
    "src/style_rotation/data/forward_return_contracts.py",
    "src/style_rotation/data/forward_return_publication.py",
    "src/style_rotation/factor/contracts.py",
    "src/style_rotation/factor/service.py",
    "src/style_rotation/model/contracts.py",
    "src/style_rotation/model/service.py",
    "src/style_rotation/runtime/frozen_sp500_registry.py",
    "src/style_rotation/runtime/green_baseline_registry.py",
    "src/style_rotation/signal/contracts.py",
    "src/style_rotation/signal/service.py",
    "src/style_rotation/strategy/contracts.py",
    "src/style_rotation/strategy/service.py",
    "src/style_rotation/workspace/catalog.py",
    "tests/integration/test_v022_recovery_drill.py",
    "v0.2/catalogs/README.md",
    "v0.2/tools/validate_catalogs.py",
    "v0.22/catalogs/README.md",
)

LEGACY_CONTRACT_PATH = re.compile(
    r"v0\.(?:2|21|22|23)[/\\](?:catalogs|contracts|manifests|policies)[/\\]"
)


def test_retired_parallel_domain_packages_cannot_return() -> None:
    retired_packages = ("backtest", "contracts", "factors", "signals")

    for package in retired_packages:
        assert not list((SOURCE / package).glob("*.py")), (
            f"Retired parallel package style_rotation.{package} was reintroduced"
        )


def test_retired_contract_and_pipeline_modules_cannot_return() -> None:
    retired_files = (
        "cli/backtest_update.py",
        "cli/web.py",
        "cli/data_update.py",
        "cli/factor_update.py",
        "cli/metrics_update.py",
        "cli/pipeline_update.py",
        "cli/signal_update.py",
        "data/cleaning.py",
        "data/acquisition.py",
        "data/bundle.py",
        "data/canonical.py",
        "data/etf/quality.py",
        "data/forward_return_calculator.py",
        "data/forward_return_engine.py",
        "data/forward_return_types.py",
        "data/models.py",
        "data/pipeline.py",
        "data/providers/base.py",
        "data/providers/fred.py",
        "data/repository.py",
        "data/service.py",
        "data/types.py",
        "data/refresh/status.py",
        "experiment/admission.py",
        "experiment/accounting.py",
        "experiment/contracts.py",
        "experiment/cost_accounting.py",
        "experiment/intervals.py",
        "experiment/performance.py",
        "factor/calculator.py",
        "factor/context_input_audit.py",
        "factor/models.py",
        "factor/payload_adapter.py",
        "lineage/models.py",
        "lineage/service.py",
        "metrics/calculator.py",
        "metrics/contracts.py",
        "metrics/repository.py",
        "metrics/service.py",
        "ops/environment.py",
        "persistence/models.py",
        "signal/calculator.py",
        "core/runtime_errors.py",
        "signal/models.py",
    )

    reintroduced = [path for path in retired_files if (SOURCE / path).is_file()]
    assert reintroduced == []


def test_pre_v024_contract_authorities_are_directly_deleted() -> None:
    retained = sorted(
        path.relative_to(ROOT).as_posix()
        for pattern in LEGACY_CONTRACT_GLOBS
        for path in ROOT.glob(pattern)
        if path.is_file()
    )

    assert retained == []


def test_retired_contract_builders_and_publishers_cannot_return() -> None:
    reintroduced = [path for path in RETIRED_CONTRACT_PROGRAMS if (ROOT / path).is_file()]

    assert reintroduced == []


def test_live_python_cannot_reference_pre_v024_contract_paths() -> None:
    allowed_negative_tests = {
        "tests/unit/test_contract_governance.py",
        "tests/unit/test_v024_factor_registry.py",
    }
    violations: list[str] = []
    for scan_root in (ROOT / "src", ROOT / "tests", ROOT / "scripts", ROOT / "migrations"):
        for path in scan_root.rglob("*.py"):
            relative = path.relative_to(ROOT).as_posix()
            if relative in allowed_negative_tests:
                continue
            source = path.read_text(encoding="utf-8")
            for line_number, line in enumerate(source.splitlines(), start=1):
                if LEGACY_CONTRACT_PATH.search(line):
                    violations.append(f"{relative}:{line_number}: {line.strip()}")
            tree = ast.parse(source, filename=str(path))
            string_literals = "/".join(
                node.value
                for node in ast.walk(tree)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            )
            if LEGACY_CONTRACT_PATH.search(string_literals):
                violations.append(f"{relative}: split legacy contract path literals")

    assert violations == []


def test_retired_contract_types_cannot_hide_in_current_modules() -> None:
    data_contracts = (SOURCE / "data" / "contracts.py").read_text(encoding="utf-8")
    yahoo_adapter = (SOURCE / "data" / "providers" / "yahoo.py").read_text(encoding="utf-8")

    assert "DataContractSpec" not in data_contracts
    assert "class YahooFinanceProvider" not in yahoo_adapter
    assert "MarketPriceRecord" not in yahoo_adapter
    assert "ProviderBatch" not in yahoo_adapter


def test_live_python_cannot_import_retired_contract_lanes() -> None:
    violations: list[str] = []
    for scan_root in (ROOT / "src", ROOT / "tests", ROOT / "scripts", ROOT / "migrations"):
        for path in scan_root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                modules: tuple[str, ...] = ()
                if isinstance(node, ast.Import):
                    modules = tuple(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    modules = (node.module,)
                for module in modules:
                    if module in RETIRED_MODULES or any(
                        module == prefix or module.startswith(f"{prefix}.")
                        for prefix in RETIRED_PACKAGE_PREFIXES
                    ):
                        relative = path.relative_to(ROOT).as_posix()
                        violations.append(f"{relative}:{node.lineno}: {module}")

    assert violations == []


def test_current_runtime_does_not_restore_exact_four_assumptions() -> None:
    excluded = SOURCE / "runtime" / "legacy_compat_runtime.py"
    forbidden = (
        'CANDIDATE_SYMBOLS = ("IWF", "IWD", "IWO", "IWN")',
        "requires exactly four candidate assets",
        "Rank IC requires exactly four candidate ETF values",
    )

    violations = []
    for source_root in (SOURCE / "v022", SOURCE / "v023"):
        for path in source_root.rglob("*.py"):
            if path == excluded:
                continue
            content = path.read_text(encoding="utf-8")
            for token in forbidden:
                if token in content:
                    violations.append(f"{path.relative_to(ROOT).as_posix()}: {token}")

    assert violations == []


def test_public_api_declares_the_active_contract_and_keeps_historical_read_schemas() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    api_source = (SOURCE / "api" / "app.py").read_text(encoding="utf-8")
    schema_source = (SOURCE / "api" / "schemas.py").read_text(encoding="utf-8")
    openapi_path = ROOT / "frontend" / "src" / "api" / "openapi.generated.json"
    openapi_source = openapi_path.read_text(encoding="utf-8")

    from style_rotation.config.current_release import current_release_manifest

    version = ".".join(current_release_manifest().system_version.split(".")[:2])
    assert f"# MigratoryBird · v{version}" in readme
    for content in (readme, api_source, schema_source, openapi_source):
        assert "v0.23.0" not in content

    document = json.loads(openapi_source)
    schemas = document["components"]["schemas"]
    assert not any("GraphDraft" in name or "GraphSuite" in name for name in schemas)
    assert "CurrentExperimentTaskResponse" in schemas
    assert "CurrentExperimentResultResponse" in schemas
    paths = document["paths"]
    assert not any("graph" in path.lower() or "suite" in path.lower() for path in paths)
