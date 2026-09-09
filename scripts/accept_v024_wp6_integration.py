from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient

from style_rotation.api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "reports" / "v0.24" / "wp6-api-frontend-baseline.v0.24.json"
CASES = (
    ROOT
    / "tests"
    / "fixtures"
    / "v024"
    / "wp6_api_frontend_acceptance_cases.v0.24.json"
)
OPENAPI = ROOT / "frontend" / "src" / "api" / "openapi.generated.json"
DEFAULT_OUTPUT = (
    ROOT / "reports" / "v0.24" / "wp6-6-api-frontend-acceptance.v0.24.json"
)
WORK_PACKAGE_REPORTS = {
    "WP6.1": ROOT / "reports" / "v0.24" / "wp6-1-api-contract.v0.24.json",
    "WP6.2": ROOT / "reports" / "v0.24" / "wp6-2-session-progress.v0.24.json",
    "WP6.3": ROOT / "reports" / "v0.24" / "wp6-3-frontend-state-routing.v0.24.json",
    "WP6.4": ROOT / "reports" / "v0.24" / "wp6-4-research-catalog.v0.24.json",
    "WP6.5": ROOT / "reports" / "v0.24" / "wp6-5-run-results.v0.24.json",
}
FRONTEND_SOURCE = ROOT / "frontend" / "src"
FRONTEND_DIST = ROOT / "frontend" / "dist"
MAIN_JOURNEY_TEST = FRONTEND_SOURCE / "test" / "ResearchLaunchFlow.test.tsx"
MOUNTED_FLOW_NAME = (
    "mounted main journey crosses every research step and hands one task to the run page"
)
MOUNTED_FLOW_MARKERS = (
    'name: "2 · Factors"',
    'name: "3 · Model"',
    'name: "4 · Strategy"',
    'name: "5 · Launch"',
    'window.location.pathname).toBe("/experiments")',
    "toHaveLength(1)",
)
HTTP_METHODS = {"delete", "get", "head", "options", "patch", "post", "put", "trace"}


class _Reader:
    def database_revision(self) -> str:
        return "v024-wp6-integration-acceptance"


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"Expected a JSON object: {path}")
    return value


def _relative(path: Path) -> str:
    return str(path.relative_to(ROOT)).replace("\\", "/")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(command: list[str], *, cwd: Path = ROOT) -> str:
    completed = subprocess.run(
        command,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise RuntimeError(f"WP6.6 gate failed: {' '.join(command)}\n{output}")
    return output


def _node() -> str:
    executable = shutil.which("node")
    if executable is None:
        raise RuntimeError("Node.js is required for WP6.6 acceptance")
    return executable


def _dist_snapshot() -> dict[str, object]:
    records: list[dict[str, object]] = []
    for path in sorted(FRONTEND_DIST.rglob("*")):
        if not path.is_file():
            continue
        data = path.read_bytes()
        records.append(
            {
                "path": _relative(path),
                "byte_count": len(data),
                "gzip_byte_count": len(gzip.compress(data, compresslevel=9, mtime=0)),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        )
    return {
        "artifact_count": len(records),
        "byte_count": sum(cast(int, item["byte_count"]) for item in records),
        "gzip_byte_count": sum(
            cast(int, item["gzip_byte_count"]) for item in records
        ),
        "artifacts": records,
    }


def _frontend_test_snapshot() -> dict[str, object]:
    test_paths = sorted(FRONTEND_SOURCE.rglob("*.test.ts")) + sorted(
        FRONTEND_SOURCE.rglob("*.test.tsx")
    )
    case_pattern = re.compile(r"\b(?:it|test)(?:\.each\([^)]*\))?\s*\(")
    mounted = [
        path
        for path in test_paths
        if "@testing-library/react" in path.read_text(encoding="utf-8")
    ]
    return {
        "file_count": len(test_paths),
        "source_case_count": sum(
            len(case_pattern.findall(path.read_text(encoding="utf-8")))
            for path in test_paths
        ),
        "mounted_component_test_file_count": len(mounted),
        "mounted_component_test_files": [_relative(path) for path in mounted],
        "files": [
            {"path": _relative(path), "sha256": _sha256(path)} for path in test_paths
        ],
    }


def _source_snapshot() -> dict[str, object]:
    paths = sorted(
        path
        for path in FRONTEND_SOURCE.rglob("*")
        if path.is_file()
    )
    paths.extend(
        ROOT / path
        for path in (
            "src/style_rotation/api/actor_context.py",
            "src/style_rotation/api/app.py",
            "src/style_rotation/api/errors.py",
            "src/style_rotation/api/experiment_results.py",
            "src/style_rotation/api/experiment_tasks.py",
            "src/style_rotation/api/schemas.py",
            "src/style_rotation/factor/library_api.py",
        )
    )
    records = [
        {
            "path": _relative(path),
            "byte_count": len(path.read_bytes()),
            "sha256": _sha256(path),
        }
        for path in sorted(set(paths))
    ]
    aggregate = "\n".join(
        f"{item['path']}\0{item['sha256']}\0{item['byte_count']}" for item in records
    ).encode()
    return {
        "aggregate_sha256": hashlib.sha256(aggregate).hexdigest(),
        "file_count": len(records),
        "byte_count": sum(cast(int, item["byte_count"]) for item in records),
        "files": records,
    }


def _work_package_evidence(
    *, fixture_sha256: str, frozen_case_keys: set[str]
) -> tuple[dict[str, object], dict[str, str]]:
    packages: dict[str, object] = {}
    combined: dict[str, str] = {}
    duplicates: list[str] = []
    for work_package, path in WORK_PACKAGE_REPORTS.items():
        report = _load(path)
        if report.get("status") != "passed":
            raise RuntimeError(f"{work_package} is not accepted")
        frozen = report.get("frozen_cases")
        if not isinstance(frozen, dict):
            raise RuntimeError(f"{work_package} has no frozen-case evidence")
        if frozen.get("fixture_sha256") != fixture_sha256:
            raise RuntimeError(f"{work_package} was accepted against another fixture")
        evidence = frozen.get("case_evidence", frozen.get("case_tests", {}))
        if not isinstance(evidence, dict):
            raise RuntimeError(f"{work_package} has malformed case evidence")
        for case_key, value in evidence.items():
            key = str(case_key)
            if key in combined:
                duplicates.append(key)
            combined[key] = str(value)
        packages[work_package] = {
            "path": _relative(path),
            "sha256": _sha256(path),
            "accepted_at": report.get("accepted_at"),
            "case_keys": sorted(str(key) for key in evidence),
        }
    if duplicates:
        raise RuntimeError(f"Frozen cases have duplicate owners: {sorted(duplicates)}")
    if set(combined) != frozen_case_keys:
        missing = sorted(frozen_case_keys - set(combined))
        unexpected = sorted(set(combined) - frozen_case_keys)
        raise RuntimeError(
            f"Frozen-case evidence is incomplete; missing={missing}, unexpected={unexpected}"
        )
    return packages, dict(sorted(combined.items()))


def _assert_mounted_main_journey() -> None:
    source = MAIN_JOURNEY_TEST.read_text(encoding="utf-8")
    if MOUNTED_FLOW_NAME not in source:
        raise RuntimeError("The mounted end-to-end research journey is missing")
    missing = [marker for marker in MOUNTED_FLOW_MARKERS if marker not in source]
    if missing:
        raise RuntimeError(f"The mounted main journey is incomplete: {missing}")


def _api_snapshot(runtime_openapi: dict[str, Any]) -> dict[str, object]:
    paths = cast(dict[str, dict[str, Any]], runtime_openapi["paths"])
    operations = sorted(
        f"{method.upper()} {path}"
        for path, path_item in paths.items()
        for method in path_item
        if method in HTTP_METHODS
    )
    app = create_app()
    expected = {
        "/api/v2/health": 200,
        "/api/v2/runtime-status": 200,
        "/api/v2/capabilities": 200,
        (
            "/api/v2/current/research-methods?activation_channel="
            "research_us_stock_sp500_historical"
        ): 200,
        "/favicon.ico": 404,
        "/": 200,
    }
    responses: list[dict[str, object]] = []
    with TestClient(app) as client:
        for endpoint, expected_status in expected.items():
            response = client.get(endpoint)
            if response.status_code != expected_status:
                raise RuntimeError(
                    f"HTTP smoke failed: {endpoint} returned {response.status_code}"
                )
            responses.append(
                {
                    "endpoint": endpoint,
                    "status_code": response.status_code,
                    "byte_count": len(response.content),
                }
            )
        runtime = client.get("/api/v2/runtime-status").json()
        capabilities = client.get("/api/v2/capabilities").json()
    product = next(item for item in capabilities["domains"] if item["key"] == "product")
    if (
        runtime["product_operations_allowed"] is not True
        or product["availability"] != "available"
        or product["delivery_milestone"] != "P4"
    ):
        raise RuntimeError("Product promotion is not explicit and available")
    return {
        "path_count": len(paths),
        "operation_count": len(operations),
        "schema_count": len(runtime_openapi["components"]["schemas"]),
        "operations": operations,
        "smoke_responses": responses,
        "product_boundary": {
            "operations_allowed": True,
            "availability": "available",
            "delivery_milestone": "P4",
        },
    }


def run_acceptance() -> dict[str, object]:
    fixture = _load(CASES)
    cases = cast(list[dict[str, object]], fixture["cases"])
    frozen_case_keys = {str(item["case_key"]) for item in cases}
    if len(cases) != 16 or len(frozen_case_keys) != 16:
        raise RuntimeError("WP6.0 frozen acceptance inventory is no longer the 16-case baseline")
    fixture_sha256 = _sha256(CASES)
    packages, combined_evidence = _work_package_evidence(
        fixture_sha256=fixture_sha256,
        frozen_case_keys=frozen_case_keys,
    )
    _assert_mounted_main_journey()

    pytest_output = _run([sys.executable, "-m", "pytest", "tests/unit", "-q"])
    ruff_paths = [
        *sorted((ROOT / "src" / "style_rotation" / "api").glob("*.py")),
        ROOT / "src" / "style_rotation" / "factor" / "library_api.py",
        *sorted((ROOT / "tests" / "unit").glob("test_v024_wp6*.py")),
        *sorted((ROOT / "scripts").glob("*v024_wp6*.py")),
        ROOT / "scripts" / "audit_v024_api_frontend_baseline.py",
    ]
    ruff_output = _run(
        [sys.executable, "-m", "ruff", "check", *[_relative(path) for path in ruff_paths]]
    )
    mypy_output = _run(
        [
            sys.executable,
            "-m",
            "mypy",
            "src/style_rotation/api/actor_context.py",
            "src/style_rotation/api/app.py",
            "src/style_rotation/api/errors.py",
            "src/style_rotation/api/experiment_results.py",
            "src/style_rotation/api/experiment_tasks.py",
            "src/style_rotation/api/schemas.py",
        ]
    )

    node = _node()
    vitest_output = _run(
        [node, "frontend/node_modules/vitest/vitest.mjs", "run", "--root", "frontend"]
    )
    typescript_output = _run(
        [
            node,
            "frontend/node_modules/typescript/bin/tsc",
            "-b",
            "frontend/tsconfig.json",
            "--pretty",
            "false",
        ]
    )
    eslint_output = _run(
        [node, "frontend/node_modules/eslint/bin/eslint.js", "frontend/src"]
    )
    build_output = _run(
        [node, "frontend/node_modules/vite/bin/vite.js", "build", "frontend"]
    )

    generated_openapi = _load(OPENAPI)
    runtime_openapi = create_app(_Reader()).openapi()
    if generated_openapi != runtime_openapi:
        raise RuntimeError("Generated OpenAPI differs from the current runtime contract")
    api = _api_snapshot(runtime_openapi)

    baseline = _load(BASELINE)
    baseline_gzip_bytes = int(
        baseline["frontend"]["production_build"]["gzip_byte_count"]
    )
    dist = _dist_snapshot()
    accepted_gzip_bytes = cast(int, dist["gzip_byte_count"])
    change_fraction = accepted_gzip_bytes / baseline_gzip_bytes - 1.0
    limit_fraction = float(
        baseline["acceptance_policy"]["performance_comparison"][
            "bundle_regression_limit_fraction"
        ]
    )
    if change_fraction > limit_fraction:
        raise RuntimeError("WP6.6 production bundle exceeds the frozen regression limit")

    frontend_tests = _frontend_test_snapshot()
    if cast(int, frontend_tests["mounted_component_test_file_count"]) < 4:
        raise RuntimeError("Mounted frontend integration coverage regressed")

    defects = cast(list[dict[str, str]], baseline["baseline_defects"])
    closed_defects = [
        item["defect_key"] for item in defects if item["must_be_closed_by"] != "WP6.7"
    ]
    deferred_defects = [
        item["defect_key"] for item in defects if item["must_be_closed_by"] == "WP6.7"
    ]
    return {
        "schema": "migratory_bird.wp6_6_api_frontend_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP6.6",
        "status": "passed",
        "accepted_at": datetime.now(UTC).isoformat(),
        "scope": (
            "Integrated API/frontend acceptance through research configuration, explicit "
            "launch, task recovery, progress, results, maintenance, and Product boundaries"
        ),
        "frozen_cases": {
            "fixture": _relative(CASES),
            "fixture_sha256": fixture_sha256,
            "case_count": len(frozen_case_keys),
            "combined_case_evidence": combined_evidence,
            "all_cases_have_exactly_one_owner_and_executable_evidence": True,
        },
        "work_package_evidence": packages,
        "mounted_integration": {
            "main_journey": (
                f"{_relative(MAIN_JOURNEY_TEST)}::{MOUNTED_FLOW_NAME}"
            ),
            "covered_route_sequence": [
                "/research-context",
                "/factor-selection",
                "/model-setup",
                "/strategy-setup",
                "/experiment-launch",
                "/experiments",
            ],
            "single_compile_and_submit_handoff_proven": True,
            "frontend_tests": frontend_tests,
        },
        "api": {
            **api,
            "openapi": _relative(OPENAPI),
            "openapi_sha256": _sha256(OPENAPI),
            "runtime_matches_generated_openapi": True,
        },
        "frontend_bundle": {
            "baseline_gzip_byte_count": baseline_gzip_bytes,
            "accepted_gzip_byte_count": accepted_gzip_bytes,
            "change_percent": round(change_fraction * 100.0, 3),
            "regression_limit_percent": round(limit_fraction * 100.0, 3),
            "within_frozen_regression_limit": True,
            "snapshot": dist,
        },
        "baseline_defect_closure": {
            "closed_before_or_in_wp6_6": closed_defects,
            "closed_count": len(closed_defects),
            "deferred_to_wp6_7": deferred_defects,
            "wp6_6_owned_defect": "frontend_has_no_mounted_flow_coverage",
            "wp6_6_owned_defect_closed": True,
        },
        "source": _source_snapshot(),
        "verification": {
            "pytest": pytest_output,
            "ruff": ruff_output,
            "mypy_current_api_closure": mypy_output,
            "vitest": vitest_output,
            "typescript": typescript_output or "passed",
            "eslint": eslint_output or "passed",
            "production_build": build_output,
        },
        "acceptance_gates": {
            "all_16_frozen_cases_are_bound_once_and_pass": True,
            "mounted_full_research_to_run_journey_passes": True,
            "route_round_trip_and_refresh_recovery_pass": True,
            "explicit_window_confirmation_and_state_reconciliation_pass": True,
            "catalog_pagination_and_lazy_loading_pass": True,
            "compact_polling_and_result_risk_projection_pass": True,
            "maintenance_and_product_boundaries_remain_fail_closed": True,
            "runtime_openapi_matches_generated_contract": True,
            "frontend_bundle_is_within_frozen_limit": True,
            "wp6_7_cleanup_is_not_claimed_complete": True,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept MigratoryBird v0.24 WP6.6")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_acceptance()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {_relative(output)} sha256={_sha256(output)}")


if __name__ == "__main__":
    main()
