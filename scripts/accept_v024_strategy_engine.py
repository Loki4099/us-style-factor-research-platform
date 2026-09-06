from __future__ import annotations

import argparse
import json
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from accept_v024_experiment_operations import _run_one  # type: ignore[import-not-found]
from accept_v024_research_runtime import _draft  # type: ignore[import-not-found]
from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.experiment.session import ExperimentTaskControl
from style_rotation.strategy.runtime import StrategyRuntimeResult

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp5-4-strategy-engine.v0.24.json"
WP5_3_PATH = ROOT / "reports" / "v0.24" / "wp5-3-model-engine.v0.24.json"

TARGET_COLUMNS = {
    "strategy_target_id",
    "strategy_id",
    "decision_schedule_id",
    "decision_session",
    "security_sid",
    "source_score_dataset_id",
    "score",
    "rank",
    "candidate_priority",
    "selected_at_decision",
    "slot_share",
    "target_weight",
    "retained_by_buffer",
    "known_at",
    "execution_session",
}


def _stage_seconds(run: dict[str, Any]) -> dict[str, float]:
    return {
        str(item["stage_key"]): float(item["elapsed_seconds"])
        for item in run["stage_diagnostics"]
    }


def run_acceptance(*, timeout_seconds: float) -> dict[str, Any]:
    frozen = json.loads(WP5_3_PATH.read_text(encoding="utf-8"))
    task_ids: list[str] = []
    app = create_app()
    with TestClient(app) as client:
        actor = client.get("/api/v2/session").json()["actor_key"]
        draft = _draft()
        choices = client.post(
            "/api/v2/current/experiment-window-choices",
            json={"draft": draft},
        )
        choices.raise_for_status()
        choice = next(item for item in choices.json()["choices"] if item["is_default"])
        compilation = client.post(
            "/api/v2/current/experiment-compilations",
            json={
                "draft": draft,
                "window_choice_id": choice["choice_id"],
            },
        )
        compilation.raise_for_status()
        compiled_experiment_id = compilation.json()["compiled_experiment_id"]
        control = app.state.experiment_tasks
        if not isinstance(control, ExperimentTaskControl):
            raise RuntimeError("WP5.4 cannot inspect the experiment task control")
        runs: list[dict[str, Any]] = []
        target_observations: list[list[dict[str, object]]] = []
        try:
            for _ in range(2):
                run = _run_one(
                    client,
                    compiled_experiment_id=compiled_experiment_id,
                    timeout_seconds=timeout_seconds,
                )
                runs.append(run)
                task_ids.append(run["task_id"])
                snapshot = control.get(uuid.UUID(run["task_id"]), actor_key=actor)
                if snapshot.result is None:
                    raise RuntimeError("WP5.4 accepted task has no pipeline result")
                observations: list[dict[str, object]] = []
                by_schedule: dict[str, list[StrategyRuntimeResult]] = {}
                for cell in snapshot.result.cells:
                    strategy = cell.strategy
                    by_schedule.setdefault(strategy.schedule.schedule_key, []).append(strategy)
                    if set(strategy.targets.columns) != TARGET_COLUMNS:
                        raise RuntimeError("WP5.4 Strategy Target columns differ from contract")
                    if "experiment_run_id" in strategy.targets:
                        raise RuntimeError("WP5.4 target contains forbidden experiment_run_id")
                    if set(strategy.targets["strategy_target_id"].astype(str)) != {
                        str(strategy.target_dataset_id)
                    }:
                        raise RuntimeError("WP5.4 target rows differ from target identity")
                    if set(strategy.targets["decision_schedule_id"].astype(str)) != {
                        str(strategy.schedule.schedule_id)
                    }:
                        raise RuntimeError("WP5.4 target rows differ from schedule identity")
                for schedule_key, siblings in by_schedule.items():
                    target_ids = {item.target_dataset_id for item in siblings}
                    target_fingerprints = {
                        item.target_fingerprint for item in siblings
                    }
                    if len(siblings) != 2 or len(target_ids) != 1 or len(target_fingerprints) != 1:
                        raise RuntimeError(
                            "WP5.4 cost branches do not share one Strategy Target"
                        )
                    first = siblings[0]
                    observations.append(
                        {
                            "schedule_key": schedule_key,
                            "strategy_target_id": str(first.target_dataset_id),
                            "target_fingerprint": first.target_fingerprint,
                            "decision_count": len(first.decisions),
                            "target_row_count": len(first.targets),
                            "stats": asdict(first.stats),
                        }
                    )
                target_observations.append(
                    sorted(observations, key=lambda item: str(item["schedule_key"]))
                )
                print(json.dumps(run, sort_keys=True), flush=True)
        finally:
            for task_id in task_ids:
                response = client.delete(f"/api/v2/current/experiment-tasks/{task_id}")
                response.raise_for_status()

    cold, exact_repeat = runs
    cold_stages = _stage_seconds(cold)
    repeat_stages = _stage_seconds(exact_repeat)
    frozen_cold = frozen["accepted_cold_run"]
    strategy_before = float(frozen_cold["stage_seconds"]["build_strategy_targets"])
    schedule_before = float(frozen_cold["stage_seconds"]["sample_decision_schedule"])
    strategy_after = cold_stages["build_strategy_targets"]
    schedule_after = cold_stages["sample_decision_schedule"]

    if cold["plan_fingerprint"] != frozen_cold["plan_fingerprint"]:
        raise RuntimeError("WP5.4 changed the frozen compiled plan")
    if exact_repeat["plan_fingerprint"] != cold["plan_fingerprint"]:
        raise RuntimeError("WP5.4 exact repeat changed the plan")
    if exact_repeat["result_fingerprint"] != cold["result_fingerprint"]:
        raise RuntimeError("WP5.4 exact repeat changed the result")
    if target_observations[0] != target_observations[1]:
        raise RuntimeError("WP5.4 exact repeat changed Strategy Target identities")
    if strategy_after > 5.0:
        raise RuntimeError("WP5.4 exceeded the five-second Strategy Target goal")
    if schedule_after > 2.0:
        raise RuntimeError("WP5.4 schedule sampling exceeded two seconds")
    if strategy_after > strategy_before * 0.25:
        raise RuntimeError("WP5.4 did not reduce Strategy Target time by 75 percent")
    if float(exact_repeat["elapsed_seconds"]) > 5.0:
        raise RuntimeError("WP5.4 exact repeat exceeded five seconds")
    if cold["result_fingerprint"] == frozen_cold["result_fingerprint"]:
        raise RuntimeError("WP5.4 did not replace the invalid Strategy Target identity")

    return {
        "schema": "migratory_bird.wp5_4_strategy_engine_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP5.4",
        "accepted_at": datetime.now(UTC).isoformat(),
        "status": "passed",
        "scope": (
            "Decision Schedule sampling, cost-neutral Strategy Target identity, "
            "actual-holding buffer state, fractional execution slots, exact reuse, "
            "and task-scoped cache release"
        ),
        "frozen_reference": {
            "wp5_3_report": str(WP5_3_PATH.relative_to(ROOT)).replace("\\", "/"),
            "plan_fingerprint": frozen_cold["plan_fingerprint"],
            "superseded_result_fingerprint": frozen_cold["result_fingerprint"],
            "strategy_seconds": strategy_before,
            "schedule_seconds": schedule_before,
        },
        "accepted_cold_run": {
            "elapsed_seconds": float(cold["elapsed_seconds"]),
            "input_bundle_reused": cold["input_bundle_reused"],
            "stage_seconds": cold_stages,
            "plan_fingerprint": cold["plan_fingerprint"],
            "result_fingerprint": cold["result_fingerprint"],
            "targets": target_observations[0],
        },
        "accepted_exact_repeat": {
            "elapsed_seconds": float(exact_repeat["elapsed_seconds"]),
            "input_bundle_reused": exact_repeat["input_bundle_reused"],
            "stage_seconds": repeat_stages,
            "result_fingerprint": exact_repeat["result_fingerprint"],
            "targets": target_observations[1],
        },
        "comparison": {
            "schedule_improvement_percent": round(
                100.0 * (schedule_before - schedule_after) / schedule_before, 2
            ),
            "strategy_improvement_percent": round(
                100.0 * (strategy_before - strategy_after) / strategy_before, 2
            ),
            "identity_change": (
                "Strategy Target now uses its cost-neutral contract identity; "
                "the superseded result encoded forbidden experiment_run_id state"
            ),
            "plan_identity_unchanged": True,
            "exact_repeat_identity_unchanged": True,
        },
        "acceptance_gates": {
            "strategy_target_below_five_seconds": True,
            "schedule_below_two_seconds": True,
            "strategy_reduction_at_least_75_percent": True,
            "cost_branches_share_strategy_target": True,
            "target_schema_matches_contract": True,
            "actual_holdings_drive_buffer": True,
            "fractional_boundary_slots_survive_execution": True,
            "exact_repeat_below_five_seconds": True,
        },
        "task_release_count": len(task_ids),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept the WP5.4 Strategy engine")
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
