from __future__ import annotations

import gzip
import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from style_rotation.api.app import create_app
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.config.current_release import current_release_manifest

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "migratorybird-v0.24-final-acceptance.json"
OPENAPI = ROOT / "frontend" / "src" / "api" / "openapi.generated.json"
WP5_ACCEPTANCE = ROOT / "reports" / "v0.24" / "wp5-7-final-acceptance.v0.24.json"
WP6_ACCEPTANCE = ROOT / "reports" / "v0.24" / "wp6-6-api-frontend-acceptance.v0.24.json"

RETIRED_PATHS = (
    "v0.1",
    "v0.2",
    "v0.21",
    "v0.22",
    "v0.23",
    "maintenance",
    "src/style_rotation/compatibility",
    "src/style_rotation/data/consumer",
    "src/style_rotation/domain",
    "src/style_rotation/lineage",
    "src/style_rotation/metrics",
    "src/style_rotation/multi_market",
    "src/style_rotation/ops",
    "src/style_rotation/storage",
    "src/style_rotation/v023",
    "src/style_rotation/catalog/asset_repository.py",
    "src/style_rotation/catalog/dynamic_universe.py",
    "src/style_rotation/catalog/models.py",
    "src/style_rotation/catalog/versioning.py",
    "src/style_rotation/cli/web.py",
    "src/style_rotation/core/runtime_errors.py",
    "src/style_rotation/data/acquisition.py",
    "src/style_rotation/data/bundle.py",
    "src/style_rotation/data/canonical.py",
    "src/style_rotation/data/etf/quality.py",
    "src/style_rotation/data/forward_return_calculator.py",
    "src/style_rotation/data/forward_return_engine.py",
    "src/style_rotation/data/forward_return_types.py",
    "src/style_rotation/data/models.py",
    "src/style_rotation/data/service.py",
    "src/style_rotation/data/refresh/status.py",
    "src/style_rotation/ops/backup.py",
    "src/style_rotation/ops/worker.py",
    "src/style_rotation/experiment/accounting.py",
    "src/style_rotation/experiment/contracts.py",
    "src/style_rotation/experiment/cost_accounting.py",
    "src/style_rotation/experiment/intervals.py",
    "src/style_rotation/experiment/performance.py",
    "src/style_rotation/experiment/result_payload.py",
    "src/style_rotation/factor/calculator.py",
    "src/style_rotation/factor/context_broadcast.py",
    "src/style_rotation/factor/context_input_audit.py",
    "src/style_rotation/factor/payload_adapter.py",
    "src/style_rotation/signal/calculator.py",
    "src/style_rotation/strategy/topk.py",
    "scripts/export_v024_qualified_history.py",
    "scripts/import_v024_qualified_asset_metadata.py",
)

RETIRED_FRONTEND_MARKERS = (
    "experiment-detail-strip",
    "product-ranking",
    "compare-selector",
    "decision-assets",
    "workspace-control-strip",
    "signal-card",
    "model-card",
)

RETIRED_RUNTIME_TOKENS = (
    "v0.23.multi-market-data-plane",
    "strategy.v022_strategy_parameter_fingerprint",
)


class _Reader:
    def database_revision(self) -> str:
        return "v024-final-acceptance"


def _load(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise RuntimeError(f"Expected a JSON object: {path}")
    return document


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _command(
    command: list[str],
    *,
    cwd: Path = ROOT,
    environment: dict[str, str] | None = None,
) -> dict[str, object]:
    started = perf_counter()
    completed = subprocess.run(
        command,
        cwd=cwd,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed = perf_counter() - started
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise RuntimeError(f"Final gate failed: {' '.join(command)}\n{output}")
    return {
        "command": command,
        "elapsed_seconds": round(elapsed, 3),
        "output_tail": output[-4000:],
        "passed": True,
    }


def _cleanup_snapshot() -> dict[str, object]:
    retained = [path for path in RETIRED_PATHS if (ROOT / path).exists()]
    if retained:
        raise RuntimeError(f"Retired paths remain: {retained}")

    frontend_source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROOT / "frontend" / "src").rglob("*"))
        if path.is_file() and path.suffix in {".css", ".ts", ".tsx"}
    )
    retained_markers = [
        marker for marker in RETIRED_FRONTEND_MARKERS if marker in frontend_source
    ]
    if retained_markers:
        raise RuntimeError(f"Retired frontend markers remain: {retained_markers}")

    source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROOT / "src" / "style_rotation").rglob("*.py"))
    )
    retained_tokens = [token for token in RETIRED_RUNTIME_TOKENS if token in source]
    if retained_tokens:
        raise RuntimeError(f"Retired runtime identities remain: {retained_tokens}")

    style_path = ROOT / "frontend" / "src" / "styles.css"
    translation_path = ROOT / "frontend" / "src" / "i18n.ts"
    return {
        "retired_paths": list(RETIRED_PATHS),
        "retired_paths_absent": True,
        "retired_frontend_markers": list(RETIRED_FRONTEND_MARKERS),
        "retired_frontend_markers_absent": True,
        "retired_runtime_tokens": list(RETIRED_RUNTIME_TOKENS),
        "retired_runtime_tokens_absent": True,
        "stylesheet": {
            "path": _relative(style_path),
            "byte_count": style_path.stat().st_size,
            "line_count": len(style_path.read_text(encoding="utf-8").splitlines()),
            "sha256": _sha256(style_path),
        },
        "translations": {
            "path": _relative(translation_path),
            "byte_count": translation_path.stat().st_size,
            "sha256": _sha256(translation_path),
        },
    }


def _implementation_snapshot() -> dict[str, object]:
    registry = current_research_method_registry()
    keys = {
        *(item.implementation_key for item in registry.models),
        *(item.implementation_key for item in registry.strategies),
        *(item.implementation_key for item in registry.defense_timing_policies),
        *(item.implementation_key for item in registry.defense_allocation_policies),
        *(item.implementation_key for item in registry.defenses),
    }
    for key in keys:
        module_name, attribute = key.rsplit(".", 1)
        if getattr(importlib.import_module(module_name), attribute, None) is None:
            raise RuntimeError(f"Research implementation is not importable: {key}")
    return {"count": len(keys), "implementation_keys": sorted(keys), "all_importable": True}


def _openapi_snapshot() -> dict[str, object]:
    generated = json.loads(OPENAPI.read_text(encoding="utf-8"))
    runtime = create_app(_Reader()).openapi()
    if generated != runtime:
        raise RuntimeError("Generated frontend OpenAPI differs from the current runtime")
    return {
        "path": _relative(OPENAPI),
        "sha256": _sha256(OPENAPI),
        "path_count": len(generated["paths"]),
        "runtime_matches_generated": True,
    }


def _frontend_bundle_snapshot() -> dict[str, object]:
    records = []
    for path in sorted((ROOT / "frontend" / "dist").rglob("*")):
        if not path.is_file():
            continue
        payload = path.read_bytes()
        records.append(
            {
                "path": _relative(path),
                "byte_count": len(payload),
                "gzip_byte_count": len(gzip.compress(payload, compresslevel=9, mtime=0)),
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        )
    if not records:
        raise RuntimeError("Frontend production bundle is absent")
    return {
        "artifact_count": len(records),
        "byte_count": sum(int(item["byte_count"]) for item in records),
        "gzip_byte_count": sum(int(item["gzip_byte_count"]) for item in records),
        "artifacts": records,
    }


def run_acceptance() -> dict[str, object]:
    current = current_release_manifest()
    prior_reports = {}
    for key, path in {"WP5.7": WP5_ACCEPTANCE, "WP6.6": WP6_ACCEPTANCE}.items():
        report = _load(path)
        if report.get("status") != "passed" or report.get("release_key") != current.release_key:
            raise RuntimeError(f"{key} acceptance is missing or does not bind the current release")
        prior_reports[key] = {"path": _relative(path), "sha256": _sha256(path)}

    test_database_url = os.getenv("STYLE_ROTATION_TEST_DATABASE_URL")
    if not test_database_url:
        raise RuntimeError("STYLE_ROTATION_TEST_DATABASE_URL is required for final acceptance")
    test_environment = {**os.environ, "STYLE_ROTATION_TEST_DATABASE_URL": test_database_url}
    pnpm = shutil.which("pnpm")
    if pnpm is None:
        raise RuntimeError("pnpm is required for final acceptance")

    commands = {
        "contract_release": _command(
            [sys.executable, "scripts/validate_current_contract_release.py"]
        ),
        "python_unit": _command(
            [sys.executable, "-m", "pytest", "tests/unit", "-q", "-p", "no:cacheprovider"]
        ),
        "postgresql_baseline": _command(
            [
                sys.executable,
                "-m",
                "pytest",
                "tests/integration/test_v024_database_baseline.py",
                "-q",
                "-p",
                "no:cacheprovider",
            ],
            environment=test_environment,
        ),
        "ruff": _command(
            [sys.executable, "-m", "ruff", "check", "--no-cache", "src", "tests", "scripts"]
        ),
        "mypy": _command([sys.executable, "-m", "mypy", "--no-incremental"]),
        "frontend_tests": _command([pnpm, "run", "test", "--", "--run"], cwd=ROOT / "frontend"),
        "frontend_types": _command([pnpm, "run", "typecheck"], cwd=ROOT / "frontend"),
        "frontend_lint": _command([pnpm, "run", "lint"], cwd=ROOT / "frontend"),
        "frontend_build": _command([pnpm, "run", "build"], cwd=ROOT / "frontend"),
    }

    return {
        "schema": "migratory_bird.final_acceptance.v0.24",
        "release_key": current.release_key,
        "system_version": current.system_version,
        "contract_release_sha256": current.contract_release.manifest_sha256,
        "status": "passed",
        "accepted_at": datetime.now(UTC).isoformat(),
        "scope": (
            "WP0-WP7A plus Product accepted implementation, retired contract/code/data cleanup, "
            "complete current-source validation, PostgreSQL baseline, generated OpenAPI, and "
            "production frontend bundle"
        ),
        "prior_acceptance": prior_reports,
        "cleanup": _cleanup_snapshot(),
        "research_implementations": _implementation_snapshot(),
        "openapi": _openapi_snapshot(),
        "frontend_bundle": _frontend_bundle_snapshot(),
        "verification": commands,
        "acceptance_gates": {
            "single_v024_contract_release": True,
            "pre_v024_version_directories_absent": True,
            "retired_runtime_clusters_absent": True,
            "retired_frontend_assets_and_copy_absent": True,
            "all_registered_research_implementations_importable": True,
            "complete_python_unit_suite_passes": True,
            "postgresql_v024_baseline_passes": True,
            "strict_mypy_passes_for_all_current_source": True,
            "ruff_passes_for_source_tests_and_scripts": True,
            "all_frontend_tests_types_lint_and_build_pass": True,
            "runtime_openapi_matches_frontend_contract": True,
            "wp5_and_wp6_acceptance_remain_bound": True,
            "product_asset_and_factor_information_are_in_current_validation_scope": True,
        },
    }


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Accept the final MigratoryBird v0.24 release")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_acceptance()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {_relative(output)} sha256={_sha256(output)}")


if __name__ == "__main__":
    main()
