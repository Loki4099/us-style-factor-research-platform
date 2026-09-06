from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp5-7-final-acceptance.v0.24.json"
BASELINE_PATH = ROOT / "reports" / "v0.24" / "wp5-engine-baseline.v0.24.json"
INVENTORY_PATH = (
    ROOT / "reports" / "v0.24" / "wp5-7-runtime-inventory-after.v0.24.json"
)
CORRECTNESS_PATH = (
    ROOT / "tests" / "fixtures" / "v024" / "wp5_correctness_cases.v0.24.json"
)

WORK_PACKAGE_REPORTS = {
    "WP5.1": ROOT / "reports" / "v0.24" / "wp5-1-experiment-flow.v0.24.json",
    "WP5.2": ROOT / "reports" / "v0.24" / "wp5-2-run-data-plane.v0.24.json",
    "WP5.3": ROOT / "reports" / "v0.24" / "wp5-3-model-engine.v0.24.json",
    "WP5.4": ROOT / "reports" / "v0.24" / "wp5-4-strategy-engine.v0.24.json",
    "WP5.5": ROOT / "reports" / "v0.24" / "wp5-5-backtest-evaluation.v0.24.json",
    "WP5.6": ROOT / "reports" / "v0.24" / "wp5-6-task-session-progress.v0.24.json",
}

CORRECTNESS_TESTS = {
    "label_crosses_membership_exit": (
        "tests/unit/test_v024_signal_model_runtime.py::"
        "test_target_cohort_is_frozen_but_outcome_can_cross_membership_exit"
    ),
    "boundary_tie_positions_are_consumed": (
        "tests/unit/test_v024_defense_and_execution_constraints.py::"
        "test_execution_preserves_declared_fractional_boundary_tie_slots"
    ),
    "half_k_buffer_uses_actual_holdings": (
        "tests/unit/test_v024_defense_and_execution_constraints.py::"
        "test_half_k_buffer_uses_executed_holdings_not_an_unfilled_prior_target"
    ),
    "result_path_starts_at_one": (
        "tests/unit/test_v024_strategy_experiment_runtime.py::"
        "test_cost_sensitivity_reuses_gross_path_semantics"
    ),
    "sharpe_uses_reserve_intervals": (
        "tests/unit/test_v024_strategy_experiment_runtime.py::"
        "test_sharpe_rate_axis_uses_interval_start_and_act_365_simple_accrual"
    ),
    "final_run_identity_is_late_bound": (
        "tests/unit/test_v024_strategy_experiment_runtime.py::"
        "test_final_run_identity_is_late_bound_and_not_a_compile_time_cell_id"
    ),
    "failed_branch_preserves_independent_siblings": (
        "tests/unit/test_v024_strategy_experiment_runtime.py::"
        "test_failed_branch_preserves_independent_siblings_and_forbids_promotion"
    ),
}

RETIRED_PATHS = (
    "reports/v0.24/wp5-7-runtime-inventory-before.v0.24.json",
    "src/style_rotation/experiment/benchmark.py",
    "src/style_rotation/experiment/compare.py",
    "src/style_rotation/experiment/comparison.py",
    "src/style_rotation/experiment/diagnostics/__init__.py",
    "src/style_rotation/experiment/diagnostics/settings.py",
    "src/style_rotation/experiment/ranking.py",
    "src/style_rotation/strategy/calculator.py",
    "src/style_rotation/strategy/product_service.py",
    "tests/unit/test_experiment_benchmark.py",
    "tests/unit/test_experiment_compare.py",
    "tests/unit/test_experiment_ranking.py",
    "tests/unit/test_processing_diagnostic_settings.py",
    "tests/unit/test_strategy_calculator.py",
)

ACTIVE_RESEARCH_MODULES = {
    "style_rotation.experiment.backtest_runtime",
    "style_rotation.experiment.compilation",
    "style_rotation.experiment.evaluation_runtime",
    "style_rotation.experiment.execution_constraints",
    "style_rotation.experiment.run_context",
    "style_rotation.experiment.runtime",
    "style_rotation.experiment.schedule",
    "style_rotation.experiment.session",
    "style_rotation.model.runtime",
    "style_rotation.strategy.defense",
    "style_rotation.strategy.runtime",
    "style_rotation.runtime.current_state",
    "style_rotation.runtime.trainable_aggregation",
    "style_rotation.runtime.linear_trainable_aggregation",
    "style_rotation.runtime.tree_trainable_aggregation",
    "style_rotation.runtime.lightgbm_trainable_aggregation",
    "style_rotation.runtime.xgboost_trainable_aggregation",
}

DYNAMIC_MODEL_MODULES = {
    "style_rotation.runtime.linear_trainable_aggregation",
    "style_rotation.runtime.tree_trainable_aggregation",
    "style_rotation.runtime.lightgbm_trainable_aggregation",
    "style_rotation.runtime.xgboost_trainable_aggregation",
}


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"Expected a JSON object: {path}")
    return value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _relative(path: Path) -> str:
    return str(path.relative_to(ROOT)).replace("\\", "/")


def _run_correctness_tests() -> str:
    command = [
        sys.executable,
        "-m",
        "pytest",
        *CORRECTNESS_TESTS.values(),
        "-q",
    ]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise RuntimeError(f"WP5.7 correctness tests failed:\n{output}")
    return output


def run_acceptance() -> dict[str, Any]:
    frozen_cases = _load(CORRECTNESS_PATH)
    case_keys = {str(item["case_key"]) for item in frozen_cases["cases"]}
    if case_keys != set(CORRECTNESS_TESTS):
        raise RuntimeError("WP5.7 correctness tests do not bind every frozen WP5.0 case")
    for node_id in CORRECTNESS_TESTS.values():
        path_text, test_name = node_id.split("::", maxsplit=1)
        source = (ROOT / path_text).read_text(encoding="utf-8")
        if f"def {test_name}(" not in source:
            raise RuntimeError(f"WP5.7 correctness test is missing: {node_id}")
    correctness_output = _run_correctness_tests()

    work_packages: dict[str, dict[str, object]] = {}
    for work_package, path in WORK_PACKAGE_REPORTS.items():
        report = _load(path)
        if report.get("status") != "passed":
            raise RuntimeError(f"{work_package} acceptance is not passed")
        work_packages[work_package] = {
            "path": _relative(path),
            "sha256": _sha256(path),
            "accepted_at": report.get("accepted_at"),
        }

    baseline = _load(BASELINE_PATH)
    final_performance = _load(WORK_PACKAGE_REPORTS["WP5.6"])
    thresholds = baseline["acceptance_policy"]["material_thresholds"]
    baseline_run = baseline["full_engine_baseline"]["cold_run"]
    median = final_performance["median"]
    median_total = float(median["cold_total_seconds"])
    median_tail = float(median["strategy_backtest_evaluation_seconds"])
    repeat_seconds = float(final_performance["exact_repeat"]["elapsed_seconds"])
    material_total = median_total <= float(thresholds["cold_total_seconds"])
    material_tail = median_tail <= float(
        thresholds["strategy_backtest_evaluation_seconds"]
    )
    if not (material_total or material_tail):
        raise RuntimeError("WP5.7 no longer meets the frozen material performance gate")
    if repeat_seconds > float(thresholds["exact_repeat_seconds"]):
        raise RuntimeError("WP5.7 exact repeat exceeds five seconds")

    stage_regressions: dict[str, float] = {}
    for stage, before_value in baseline_run["stage_seconds"].items():
        before = float(before_value)
        after = float(median["stage_seconds"][stage])
        regression = 0.0 if before == 0.0 and after == 0.0 else after / before - 1.0
        stage_regressions[str(stage)] = regression
        if regression > 0.10:
            raise RuntimeError(f"WP5.7 stage regressed more than ten percent: {stage}")

    fresh_runs = final_performance["fresh_worker_runs"]
    result_fingerprints = {str(item["result_fingerprint"]) for item in fresh_runs}
    plan_fingerprints = {str(item["plan_fingerprint"]) for item in fresh_runs}
    if len(fresh_runs) != 3 or len(result_fingerprints) != 1 or len(plan_fingerprints) != 1:
        raise RuntimeError("WP5.7 fresh-worker identity evidence is not deterministic")
    if any(item["status"] != "completed" for item in fresh_runs):
        raise RuntimeError("WP5.7 contains a failed healthy-run performance sample")

    inventory = _load(INVENTORY_PATH)
    api_entry = inventory["python"]["entrypoints"]["api"]
    reachable = set(api_entry["reachable_modules"])
    current_research = {
        module
        for module in reachable
        if module.startswith(
            (
                "style_rotation.experiment.",
                "style_rotation.model.",
                "style_rotation.strategy.",
                "style_rotation.runtime.",
            )
        )
    }
    if current_research != ACTIVE_RESEARCH_MODULES:
        unexpected = sorted(current_research - ACTIVE_RESEARCH_MODULES)
        missing = sorted(ACTIVE_RESEARCH_MODULES - current_research)
        raise RuntimeError(
            f"WP5.7 active research closure changed; unexpected={unexpected}, missing={missing}"
        )
    dynamic_modules = set(api_entry["registry_dynamic_modules"])
    if dynamic_modules != DYNAMIC_MODEL_MODULES:
        raise RuntimeError("WP5.7 runtime inventory did not resolve all model adapters")

    remaining_retired = [path for path in RETIRED_PATHS if (ROOT / path).exists()]
    if remaining_retired:
        raise RuntimeError(f"WP5.7 retired paths still exist: {remaining_retired}")
    unreachable = set(inventory["python"]["unreachable_candidates"])
    deferred_product_modules = sorted(
        module
        for module in unreachable
        if module.startswith(
            (
                "style_rotation.ops.",
                "style_rotation.product.",
                "style_rotation.runtime.product_",
            )
        )
    )

    baseline_total = float(baseline_run["elapsed_seconds"])
    baseline_tail = float(baseline_run["strategy_backtest_evaluation_seconds"])
    return {
        "schema": "migratory_bird.wp5_7_final_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP5.7",
        "status": "passed",
        "accepted_at": datetime.now(UTC).isoformat(),
        "scope": (
            "WP5.0 correctness gates, WP5.1-WP5.6 acceptance closure, frozen "
            "performance comparison, active runtime reachability, and superseded orphan cleanup"
        ),
        "correctness": {
            "fixture": _relative(CORRECTNESS_PATH),
            "fixture_sha256": _sha256(CORRECTNESS_PATH),
            "case_tests": CORRECTNESS_TESTS,
            "pytest": correctness_output,
            "all_frozen_cases_bound_and_passed": True,
        },
        "work_package_evidence": work_packages,
        "performance": {
            "baseline_total_seconds": baseline_total,
            "median_total_seconds": median_total,
            "total_improvement_percent": (baseline_total - median_total) / baseline_total * 100.0,
            "baseline_strategy_backtest_evaluation_seconds": baseline_tail,
            "median_strategy_backtest_evaluation_seconds": median_tail,
            "tail_improvement_percent": (baseline_tail - median_tail) / baseline_tail * 100.0,
            "exact_repeat_seconds": repeat_seconds,
            "material_total_gate": material_total,
            "material_tail_gate": material_tail,
            "all_stage_regressions_not_above_ten_percent": True,
            "stage_regression_fraction": stage_regressions,
            "fresh_worker_count": len(fresh_runs),
            "plan_fingerprint": next(iter(plan_fingerprints)),
            "result_fingerprint": next(iter(result_fingerprints)),
        },
        "runtime_closure": {
            "inventory": _relative(INVENTORY_PATH),
            "inventory_sha256": _sha256(INVENTORY_PATH),
            "active_research_modules": sorted(current_research),
            "registry_dynamic_model_modules": sorted(dynamic_modules),
            "retired_paths": list(RETIRED_PATHS),
            "retired_paths_absent": True,
            "deferred_product_modules": deferred_product_modules,
            "deferred_product_boundary": (
                "unreachable from current API and retained for the dedicated Product rebuild; "
                "not an alternative WP5 research runtime"
            ),
        },
        "acceptance_gates": {
            "seven_correctness_cases_pass": True,
            "wp5_1_through_wp5_6_pass": True,
            "three_fresh_workers_are_deterministic": True,
            "exact_repeat_below_five_seconds": True,
            "material_performance_improvement": True,
            "no_stage_regression_above_ten_percent": True,
            "only_one_active_research_runtime_closure": True,
            "registry_dynamic_adapters_are_not_misclassified": True,
            "superseded_orphan_paths_are_absent": True,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept the complete MigratoryBird v0.24 WP5")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_acceptance()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {_relative(args.output.resolve())} sha256={_sha256(args.output.resolve())}")


if __name__ == "__main__":
    main()
