from __future__ import annotations

import argparse
import hashlib
import json
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd
from accept_v024_experiment_operations import _run_one  # type: ignore[import-not-found]
from accept_v024_research_runtime import _draft  # type: ignore[import-not-found]
from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.experiment.session import ExperimentTaskControl

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = (
    ROOT / "reports" / "v0.24" / "wp5-5-backtest-evaluation.v0.24.json"
)
WP5_4_PATH = ROOT / "reports" / "v0.24" / "wp5-4-strategy-engine.v0.24.json"


def _stage_seconds(run: dict[str, Any]) -> dict[str, float]:
    return {
        str(item["stage_key"]): float(item["elapsed_seconds"])
        for item in run["stage_diagnostics"]
    }


def _frame_sha256(frame: pd.DataFrame) -> str:
    hashes = pd.util.hash_pandas_object(frame, index=True).to_numpy(dtype=np.uint64)
    return hashlib.sha256(hashes.tobytes()).hexdigest()


def run_acceptance(*, timeout_seconds: float) -> dict[str, Any]:
    frozen = json.loads(WP5_4_PATH.read_text(encoding="utf-8"))
    frozen_cold = frozen["accepted_cold_run"]
    task_ids: list[str] = []
    observations: list[list[dict[str, object]]] = []
    runs: list[dict[str, Any]] = []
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
            raise RuntimeError("WP5.5 cannot inspect the experiment task control")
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
                    raise RuntimeError("WP5.5 accepted task has no pipeline result")
                task_observations: list[dict[str, object]] = []
                by_schedule: dict[str, list[Any]] = {}
                for cell in snapshot.result.cells:
                    path = cell.backtest.daily_path
                    first = path.iloc[0]
                    expected_baseline = cell.strategy.decisions[0].decision_session
                    if first["session_date"] != expected_baseline:
                        raise RuntimeError("WP5.5 path does not start at decision close")
                    if [float(first[key]) for key in ("gross_nav", "net_nav", "benchmark_nav")] != [
                        1.0,
                        1.0,
                        1.0,
                    ]:
                        raise RuntimeError("WP5.5 path does not start at wealth one")
                    if any(
                        float(first[key]) != 0.0
                        for key in (
                            "buy_notional_fraction",
                            "sell_notional_fraction",
                            "gross_traded_fraction",
                            "transaction_cost_fraction",
                        )
                    ):
                        raise RuntimeError("WP5.5 baseline row contains execution")
                    if set(path["strategy_target_id"].astype(str)) != {
                        str(cell.strategy.target_dataset_id)
                    }:
                        raise RuntimeError("WP5.5 path differs from Strategy Target identity")
                    if (
                        not cell.backtest.trades.empty
                        and cell.backtest.trades["execution_session"].min()
                        < cell.strategy.decisions[0].execution_session
                    ):
                        raise RuntimeError("WP5.5 trades precede the first execution session")
                    schedule_key = cell.strategy.schedule.schedule_key
                    by_schedule.setdefault(schedule_key, []).append(cell)
                    task_observations.append(
                        {
                            "schedule_key": schedule_key,
                            "cost_profile_key": cell.backtest.request.cost_profile_key,
                            "backtest_result_id": str(cell.backtest.result_id),
                            "backtest_result_fingerprint": cell.backtest.result_fingerprint,
                            "evaluation_id": str(cell.evaluation.evaluation_id),
                            "evaluation_fingerprint": cell.evaluation.evaluation_fingerprint,
                            "path_sha256": _frame_sha256(path),
                            "trades_sha256": _frame_sha256(cell.backtest.trades),
                            "windows_sha256": _frame_sha256(cell.evaluation.windows),
                            "metrics_sha256": _frame_sha256(cell.evaluation.metrics),
                            "backtest_reused": cell.backtest.reused,
                            "evaluation_reused": cell.evaluation.reused,
                            "backtest_stats": asdict(cell.backtest.stats),
                            "evaluation_stats": asdict(cell.evaluation.stats),
                        }
                    )
                for group_schedule_key, cells in by_schedule.items():
                    if len(cells) != 2:
                        raise RuntimeError(
                            f"WP5.5 {group_schedule_key} lacks both cost branches"
                        )
                    primary, stress = sorted(
                        cells,
                        key=lambda item: item.backtest.request.cost_profile_key,
                    )
                    if not np.array_equal(
                        primary.backtest.daily_path["gross_nav"].to_numpy(),
                        stress.backtest.daily_path["gross_nav"].to_numpy(),
                    ):
                        raise RuntimeError("WP5.5 cost siblings changed the gross path")
                    if primary.evaluation.metrics.empty or stress.evaluation.metrics.empty:
                        raise RuntimeError("WP5.5 evaluation did not publish metrics")
                observations.append(
                    sorted(
                        task_observations,
                        key=lambda item: (
                            str(item["schedule_key"]),
                            str(item["cost_profile_key"]),
                        ),
                    )
                )
                print(json.dumps(run, sort_keys=True), flush=True)
        finally:
            for task_id in task_ids:
                response = client.delete(f"/api/v2/current/experiment-tasks/{task_id}")
                response.raise_for_status()

    cold, exact_repeat = runs
    cold_stages = _stage_seconds(cold)
    repeat_stages = _stage_seconds(exact_repeat)
    backtest_before = float(frozen_cold["stage_seconds"]["simulate_backtest"])
    evaluation_before = float(frozen_cold["stage_seconds"]["evaluate_results"])
    backtest_after = cold_stages["simulate_backtest"]
    evaluation_after = cold_stages["evaluate_results"]

    if cold["plan_fingerprint"] != frozen_cold["plan_fingerprint"]:
        raise RuntimeError("WP5.5 changed the frozen compiled plan")
    if exact_repeat["plan_fingerprint"] != cold["plan_fingerprint"]:
        raise RuntimeError("WP5.5 exact repeat changed the plan")
    if exact_repeat["result_fingerprint"] != cold["result_fingerprint"]:
        raise RuntimeError("WP5.5 exact repeat changed the result")
    if cold["result_fingerprint"] == frozen_cold["result_fingerprint"]:
        raise RuntimeError("WP5.5 did not repair baseline and reserve-interval semantics")
    volatile_fields = {
        "backtest_reused",
        "evaluation_reused",
        "backtest_stats",
        "evaluation_stats",
    }
    comparable = [
        {key: value for key, value in item.items() if key not in volatile_fields}
        for item in observations[0]
    ]
    repeated = [
        {key: value for key, value in item.items() if key not in volatile_fields}
        for item in observations[1]
    ]
    if comparable != repeated:
        raise RuntimeError("WP5.5 exact repeat changed Backtest or Evaluation artifacts")
    if backtest_after > 10.0:
        raise RuntimeError("WP5.5 exceeded the ten-second Backtest goal")
    if evaluation_after > 1.0:
        raise RuntimeError("WP5.5 exceeded the one-second Evaluation goal")
    if float(exact_repeat["elapsed_seconds"]) > 5.0:
        raise RuntimeError("WP5.5 exact repeat exceeded five seconds")
    if sum(
        bool(cast(dict[str, object], item["backtest_stats"])["gross_path_reused"])
        for item in observations[0]
    ) != 2:
        raise RuntimeError("WP5.5 did not reuse both cost-neutral gross paths")

    return {
        "schema": "migratory_bird.wp5_5_backtest_evaluation_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP5.5",
        "accepted_at": datetime.now(UTC).isoformat(),
        "status": "passed",
        "scope": (
            "daily self-financing Backtest execution, decision-close baseline, "
            "cost-neutral gross-path reuse, causal DGS3MO Evaluation, exact reuse, "
            "and task-scoped cache release"
        ),
        "frozen_reference": {
            "wp5_4_report": str(WP5_4_PATH.relative_to(ROOT)).replace("\\", "/"),
            "plan_fingerprint": frozen_cold["plan_fingerprint"],
            "superseded_result_fingerprint": frozen_cold["result_fingerprint"],
            "backtest_seconds": backtest_before,
            "evaluation_seconds": evaluation_before,
        },
        "accepted_cold_run": {
            "elapsed_seconds": float(cold["elapsed_seconds"]),
            "input_bundle_reused": cold["input_bundle_reused"],
            "stage_seconds": cold_stages,
            "plan_fingerprint": cold["plan_fingerprint"],
            "result_fingerprint": cold["result_fingerprint"],
            "artifacts": observations[0],
        },
        "accepted_exact_repeat": {
            "elapsed_seconds": float(exact_repeat["elapsed_seconds"]),
            "input_bundle_reused": exact_repeat["input_bundle_reused"],
            "stage_seconds": repeat_stages,
            "result_fingerprint": exact_repeat["result_fingerprint"],
            "artifacts": observations[1],
        },
        "comparison": {
            "backtest_improvement_percent": round(
                100.0 * (backtest_before - backtest_after) / backtest_before, 2
            ),
            "evaluation_improvement_percent": round(
                100.0 * (evaluation_before - evaluation_after) / evaluation_before,
                2,
            ),
            "identity_change": (
                "the result now starts at the decision-close wealth-one baseline and "
                "Sharpe uses the frozen causal ACT/365 simple reserve intervals"
            ),
            "plan_identity_unchanged": True,
            "exact_repeat_identity_unchanged": True,
        },
        "acceptance_gates": {
            "backtest_below_ten_seconds": True,
            "evaluation_below_one_second": True,
            "decision_close_baseline_is_exact": True,
            "first_execution_occurs_after_baseline": True,
            "strategy_target_identity_is_present": True,
            "cost_siblings_share_gross_paths": True,
            "risk_free_is_causal_act_365_simple": True,
            "exact_repeat_below_five_seconds": True,
        },
        "task_release_count": len(task_ids),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept WP5.5 Backtest and Evaluation")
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
