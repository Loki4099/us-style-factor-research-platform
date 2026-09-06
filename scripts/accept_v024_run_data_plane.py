from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from accept_v024_experiment_operations import run_acceptance as run_operation_acceptance

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp5-2-run-data-plane.v0.24.json"
BASELINE_PATH = ROOT / "reports" / "v0.24" / "wp5-engine-baseline.v0.24.json"
WP5_1_PATH = ROOT / "reports" / "v0.24" / "wp5-1-experiment-flow.v0.24.json"


def _stage_seconds(run: dict[str, Any]) -> dict[str, float]:
    return {
        str(item["stage_key"]): float(item["elapsed_seconds"])
        for item in run["stage_diagnostics"]
    }


def run_acceptance(*, timeout_seconds: float) -> dict[str, Any]:
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    wp5_1 = json.loads(WP5_1_PATH.read_text(encoding="utf-8"))
    observation = run_operation_acceptance(timeout_seconds=timeout_seconds)
    cold, exact_repeat = observation["runs"]
    cold_stages = _stage_seconds(cold)
    repeat_stages = _stage_seconds(exact_repeat)
    baseline_cold = baseline["full_engine_baseline"]["cold_run"]
    baseline_input_seconds = float(baseline_cold["stage_seconds"]["resolve_inputs"])
    observed_input_seconds = cold_stages["resolve_inputs"]
    improvement_percent = 100.0 * (
        baseline_input_seconds - observed_input_seconds
    ) / baseline_input_seconds

    if cold["input_bundle_reused"] is not False:
        raise RuntimeError("WP5.2 cold run unexpectedly reused an input bundle")
    if exact_repeat["input_bundle_reused"] is not True:
        raise RuntimeError("WP5.2 exact repeat did not reuse its exact input bundle")
    if cold["plan_fingerprint"] != wp5_1["accepted_real_run"]["plan_fingerprint"]:
        raise RuntimeError("WP5.2 changed the frozen experiment plan")
    if cold["result_fingerprint"] != wp5_1["accepted_real_run"]["result_fingerprint"]:
        raise RuntimeError("WP5.2 changed the frozen experiment result")
    if exact_repeat["result_fingerprint"] != cold["result_fingerprint"]:
        raise RuntimeError("WP5.2 exact repeat changed the experiment result")
    if observed_input_seconds > baseline_input_seconds * 0.5:
        raise RuntimeError("WP5.2 did not halve the frozen cold input-loading baseline")
    if float(exact_repeat["elapsed_seconds"]) > 5.0:
        raise RuntimeError("WP5.2 exact repeat exceeded the frozen five-second gate")

    return {
        "schema": "migratory_bird.wp5_2_run_data_plane_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP5.2",
        "accepted_at": observation["accepted_at"],
        "status": "passed",
        "scope": (
            "exact revision reads, PIT Asset Pool projection, canonical Run Input bundle, "
            "and process-local exact-identity reuse"
        ),
        "frozen_reference": {
            "baseline_report": str(BASELINE_PATH.relative_to(ROOT)).replace("\\", "/"),
            "wp5_1_report": str(WP5_1_PATH.relative_to(ROOT)).replace("\\", "/"),
            "cold_input_seconds": baseline_input_seconds,
            "cold_total_seconds": float(baseline_cold["elapsed_seconds"]),
            "plan_fingerprint": wp5_1["accepted_real_run"]["plan_fingerprint"],
            "result_fingerprint": wp5_1["accepted_real_run"]["result_fingerprint"],
        },
        "accepted_cold_run": {
            "elapsed_seconds": float(cold["elapsed_seconds"]),
            "input_bundle_reused": cold["input_bundle_reused"],
            "input_load_elapsed_seconds": float(cold["input_load_elapsed_seconds"]),
            "stage_seconds": cold_stages,
            "plan_fingerprint": cold["plan_fingerprint"],
            "result_fingerprint": cold["result_fingerprint"],
            "branch_count": cold["branch_count"],
            "schedules": cold["schedules"],
        },
        "accepted_exact_repeat": {
            "elapsed_seconds": float(exact_repeat["elapsed_seconds"]),
            "input_bundle_reused": exact_repeat["input_bundle_reused"],
            "input_load_elapsed_seconds": float(exact_repeat["input_load_elapsed_seconds"]),
            "stage_seconds": repeat_stages,
            "result_fingerprint": exact_repeat["result_fingerprint"],
        },
        "comparison": {
            "resolve_inputs_improvement_percent": round(improvement_percent, 2),
            "resolve_inputs_below_half_baseline": True,
            "cold_total_improvement_percent": round(
                100.0
                * (float(baseline_cold["elapsed_seconds"]) - float(cold["elapsed_seconds"]))
                / float(baseline_cold["elapsed_seconds"]),
                2,
            ),
            "exact_repeat_below_five_seconds": True,
            "plan_identity_unchanged": True,
            "result_identity_unchanged": True,
        },
        "task_release_count": observation["task_release_count"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept the WP5.2 run data plane")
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
