from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from style_rotation.api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ROOT
    / "tests"
    / "fixtures"
    / "v024"
    / "wp6_api_frontend_acceptance_cases.v0.24.json"
)
OPENAPI = ROOT / "frontend" / "src" / "api" / "openapi.generated.json"
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp6-5-run-results.v0.24.json"

CASE_EVIDENCE = {
    "incomplete_task_keeps_successful_results_and_failures": (
        "tests/unit/test_v024_experiment_task_api.py::"
        "test_incomplete_result_keeps_successful_branch_and_sanitized_failure; "
        "frontend/src/test/ExperimentResults.test.tsx::incomplete task renders "
        "successful result, sanitized failure, and Product prohibition together"
    ),
    "result_decimation_preserves_endpoints_and_risk_extrema": (
        "tests/unit/test_v024_experiment_task_api.py::"
        "test_result_decimation_preserves_endpoints_nav_peak_and_drawdown_trough"
    ),
}

ADDITIONAL_EVIDENCE = (
    "tests/unit/test_v024_experiment_task_api.py::"
    "test_completed_experiment_exposes_a_compact_session_owned_result",
    "tests/unit/test_v024_experiment_task_api.py::"
    "test_running_experiment_result_is_not_readable",
    "frontend/src/test/ExperimentResults.test.tsx::cached result survives a route round trip",
)

BOUND_SOURCES = (
    ROOT / "src" / "style_rotation" / "api" / "experiment_results.py",
    ROOT / "src" / "style_rotation" / "api" / "experiment_tasks.py",
    ROOT / "src" / "style_rotation" / "api" / "errors.py",
    ROOT / "frontend" / "src" / "api" / "client.ts",
    ROOT / "frontend" / "src" / "pages" / "ExperimentsPage.tsx",
    ROOT / "frontend" / "src" / "styles.css",
    ROOT / "frontend" / "src" / "test" / "ExperimentResults.test.tsx",
    ROOT / "tests" / "unit" / "test_v024_experiment_task_api.py",
)


class _Reader:
    def database_revision(self) -> str:
        return "v024-wp6-run-results-acceptance"


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"Expected a JSON object: {path}")
    return value


def _relative(path: Path) -> str:
    return str(path.relative_to(ROOT)).replace("\\", "/")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _node() -> str:
    executable = shutil.which("node")
    if executable is None:
        raise RuntimeError("Node.js is required for WP6.5 acceptance")
    return executable


def _run(command: list[str]) -> str:
    completed = subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise RuntimeError(f"WP6.5 gate failed: {' '.join(command)}\n{output}")
    return output


def _assert_source_boundaries() -> None:
    backend = BOUND_SOURCES[0].read_text(encoding="utf-8")
    frontend = (ROOT / "frontend" / "src" / "pages" / "ExperimentsPage.tsx").read_text(
        encoding="utf-8"
    )
    required_backend = (
        'frame["net_nav"].to_numpy(dtype=np.float64).argmax()',
        'frame["drawdown"].to_numpy(dtype=np.float64).argmin()',
        "sorted(positions)",
        "public_diagnostic_summary(item.summary)",
    )
    required_frontend = (
        "experiment-result-branch-tabs",
        "ResultCharts",
        "experiment-branch-failures",
        "experiment-product-gate",
    )
    if any(marker not in backend for marker in required_backend):
        raise RuntimeError("Risk-preserving result projection is incomplete")
    if any(marker not in frontend for marker in required_frontend):
        raise RuntimeError("Run/result page is missing a required WP6.5 surface")


def run_acceptance() -> dict[str, object]:
    fixture = _load(CASES)
    owned = {
        str(item["case_key"])
        for item in fixture["cases"]
        if item["owner"] == "WP6.5"
    }
    if owned != set(CASE_EVIDENCE):
        raise RuntimeError("WP6.5 does not bind every frozen acceptance case")

    pytest_output = _run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/unit/test_v024_experiment_task_api.py",
            "tests/unit/test_v024_wp6_api_contract.py",
            "-q",
        ]
    )
    node = _node()
    vitest_output = _run(
        [node, "frontend/node_modules/vitest/vitest.mjs", "run", "--root", "frontend"]
    )
    _run(
        [
            node,
            "frontend/node_modules/typescript/bin/tsc",
            "-b",
            "frontend/tsconfig.json",
            "--pretty",
            "false",
        ]
    )
    _run([node, "frontend/node_modules/eslint/bin/eslint.js", "frontend/src"])
    build_output = _run(
        [node, "frontend/node_modules/vite/bin/vite.js", "build", "frontend"]
    )
    if create_app(_Reader()).openapi() != _load(OPENAPI):
        raise RuntimeError("Generated OpenAPI differs from the current runtime contract")
    _assert_source_boundaries()

    return {
        "schema": "migratory_bird.wp6_5_run_results_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP6.5",
        "status": "passed",
        "accepted_at": datetime.now(UTC).isoformat(),
        "frozen_cases": {
            "fixture": _relative(CASES),
            "fixture_sha256": _sha256(CASES),
            "case_evidence": CASE_EVIDENCE,
            "additional_evidence": list(ADDITIONAL_EVIDENCE),
        },
        "result_projection": {
            "default_max_points_per_branch": 600,
            "allowed_max_points": [2, 2000],
            "mandatory_priority_when_capacity_allows": [
                "first_point",
                "last_point",
                "net_nav_peak",
                "deepest_net_drawdown",
                "gross_nav_peak",
                "benchmark_nav_peak",
                "nav_troughs",
            ],
            "remaining_capacity": "chronological_uniform_coverage",
            "failure_summary": "one_sanitized_public_line_max_500_characters",
        },
        "result_page": {
            "successful_branch_selector": True,
            "selected_branch_nav_and_drawdown_charts": True,
            "all_evaluation_windows": True,
            "execution_reuse_diagnostics": True,
            "incomplete_success_and_failure_co_rendering": True,
            "product_boundary": "unavailable_and_fail_closed_in_v0.24",
            "route_round_trip_result_refetch_count": 0,
        },
        "source_sha256": {_relative(path): _sha256(path) for path in BOUND_SOURCES},
        "verification": {
            "pytest": pytest_output,
            "vitest": vitest_output,
            "typescript": "passed",
            "eslint": "passed",
            "production_build": build_output,
            "openapi_sha256": _sha256(OPENAPI),
        },
        "acceptance_gates": {
            "all_owned_frozen_cases_are_bound_and_pass": True,
            "decimation_preserves_endpoints_and_primary_risk_extrema": True,
            "incomplete_result_keeps_success_and_sanitized_failure": True,
            "incomplete_result_cannot_be_product_evidence": True,
            "result_series_are_rendered_not_downloaded_and_discarded": True,
            "cached_result_survives_route_round_trip_without_refetch": True,
            "runtime_openapi_matches_generated_contract": True,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept MigratoryBird v0.24 WP6.5")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_acceptance()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {_relative(output)} sha256={_sha256(output)}")


if __name__ == "__main__":
    main()
