from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from accept_v024_experiment_operations import run_acceptance as run_operation_acceptance
from benchmark_v024_model_runtime import _benchmark as run_all_model_benchmark

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp5-3-model-engine.v0.24.json"
WP5_2_PATH = ROOT / "reports" / "v0.24" / "wp5-2-run-data-plane.v0.24.json"
MODEL_BASELINE_PATH = ROOT / "reports" / "v0.24" / "wp5-3-model-before.v0.24.json"


def _stage_seconds(run: dict[str, Any]) -> dict[str, float]:
    return {
        str(item["stage_key"]): float(item["elapsed_seconds"])
        for item in run["stage_diagnostics"]
    }


def run_acceptance(*, timeout_seconds: float) -> dict[str, Any]:
    wp5_2 = json.loads(WP5_2_PATH.read_text(encoding="utf-8"))
    model_baseline = json.loads(MODEL_BASELINE_PATH.read_text(encoding="utf-8"))
    observation = run_operation_acceptance(timeout_seconds=timeout_seconds)
    cold, exact_repeat = observation["runs"]
    cold_stages = _stage_seconds(cold)
    repeat_stages = _stage_seconds(exact_repeat)
    frozen_cold = wp5_2["accepted_cold_run"]
    frozen_stages = frozen_cold["stage_seconds"]

    assembly_before = float(frozen_stages["assemble_training_context"])
    training_before = float(frozen_stages["train_and_score_daily_model"])
    assembly_after = cold_stages["assemble_training_context"]
    training_after = cold_stages["train_and_score_daily_model"]
    combined_before = assembly_before + training_before
    combined_after = assembly_after + training_after

    all_models = run_all_model_benchmark(sessions=504, assets=40)
    baseline_checksum = str(model_baseline["result"]["result_checksum"])
    current_checksum = str(all_models["result_checksum"])

    if cold["plan_fingerprint"] != frozen_cold["plan_fingerprint"]:
        raise RuntimeError("WP5.3 changed the frozen experiment plan")
    if cold["result_fingerprint"] != frozen_cold["result_fingerprint"]:
        raise RuntimeError("WP5.3 changed the frozen experiment result")
    if exact_repeat["result_fingerprint"] != cold["result_fingerprint"]:
        raise RuntimeError("WP5.3 exact repeat changed the experiment result")
    if assembly_after > assembly_before * 0.65:
        raise RuntimeError("WP5.3 did not reduce Model context assembly by at least 35 percent")
    if training_after > training_before * 0.8:
        raise RuntimeError("WP5.3 did not reduce Ridge train-and-score by at least 20 percent")
    if combined_after > combined_before * 0.7:
        raise RuntimeError("WP5.3 did not reduce the combined Model engine by 30 percent")
    if float(exact_repeat["elapsed_seconds"]) > 5.0:
        raise RuntimeError("WP5.3 exact repeat exceeded the frozen five-second gate")
    if current_checksum != baseline_checksum:
        raise RuntimeError("WP5.3 changed at least one frozen Model/preset output")
    if len(all_models["model_results"]) != 13:
        raise RuntimeError("WP5.3 did not exercise all 13 frozen Model/preset cases")

    return {
        "schema": "migratory_bird.wp5_3_model_engine_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP5.3",
        "accepted_at": observation["accepted_at"],
        "status": "passed",
        "scope": (
            "Model training-context assembly, target panel, walk-forward folds, "
            "bounded fold execution, scoring, exact reuse, and task-scoped cache release"
        ),
        "frozen_reference": {
            "wp5_2_report": str(WP5_2_PATH.relative_to(ROOT)).replace("\\", "/"),
            "all_model_baseline_report": str(MODEL_BASELINE_PATH.relative_to(ROOT)).replace(
                "\\", "/"
            ),
            "plan_fingerprint": frozen_cold["plan_fingerprint"],
            "result_fingerprint": frozen_cold["result_fingerprint"],
            "all_model_result_checksum": baseline_checksum,
        },
        "accepted_cold_run": {
            "elapsed_seconds": float(cold["elapsed_seconds"]),
            "input_bundle_reused": cold["input_bundle_reused"],
            "stage_seconds": cold_stages,
            "plan_fingerprint": cold["plan_fingerprint"],
            "result_fingerprint": cold["result_fingerprint"],
            "branch_count": cold["branch_count"],
            "schedules": cold["schedules"],
        },
        "accepted_exact_repeat": {
            "elapsed_seconds": float(exact_repeat["elapsed_seconds"]),
            "input_bundle_reused": exact_repeat["input_bundle_reused"],
            "stage_seconds": repeat_stages,
            "result_fingerprint": exact_repeat["result_fingerprint"],
        },
        "model_engine_comparison": {
            "assembly_before_seconds": assembly_before,
            "assembly_after_seconds": assembly_after,
            "assembly_improvement_percent": round(
                100.0 * (assembly_before - assembly_after) / assembly_before, 2
            ),
            "train_and_score_before_seconds": training_before,
            "train_and_score_after_seconds": training_after,
            "train_and_score_improvement_percent": round(
                100.0 * (training_before - training_after) / training_before, 2
            ),
            "combined_before_seconds": combined_before,
            "combined_after_seconds": combined_after,
            "combined_improvement_percent": round(
                100.0 * (combined_before - combined_after) / combined_before, 2
            ),
        },
        "all_model_fixture": {
            "sessions": 504,
            "assets": 40,
            "case_count": len(all_models["model_results"]),
            "result_checksum": current_checksum,
            "output_identity_unchanged": True,
            "model_results": all_models["model_results"],
        },
        "acceptance_gates": {
            "assembly_reduction_at_least_35_percent": True,
            "train_and_score_reduction_at_least_20_percent": True,
            "combined_model_engine_reduction_at_least_30_percent": True,
            "exact_repeat_below_five_seconds": True,
            "all_frozen_model_outputs_unchanged": True,
            "plan_identity_unchanged": True,
            "result_identity_unchanged": True,
        },
        "task_release_count": observation["task_release_count"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept the WP5.3 Model engine")
    parser.add_argument("--timeout-seconds", type=float, default=900.0)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_acceptance(timeout_seconds=args.timeout_seconds)
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(encoded, encoding="utf-8")
    print(f"wrote {args.output.resolve().relative_to(ROOT)}")


if __name__ == "__main__":
    main()
