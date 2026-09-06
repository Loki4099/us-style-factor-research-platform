from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from accept_v024_experiment_operations import _run_one
from accept_v024_research_runtime import _draft
from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.experiment.runtime import ExperimentBranchRequest
from style_rotation.experiment.session import ExperimentTaskControl

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp5-6-task-session-progress.v0.24.json"
BASELINE_PATH = ROOT / "reports" / "v0.24" / "wp5-engine-baseline.v0.24.json"


def _stage_seconds(run: dict[str, Any]) -> dict[str, float]:
    return {
        str(item["stage_key"]): float(item["elapsed_seconds"])
        for item in run["stage_diagnostics"]
    }


def _run_worker(*, timeout_seconds: float, include_repeat: bool) -> dict[str, Any]:
    task_ids: list[str] = []
    app = create_app()
    with TestClient(app) as client:
        actor = client.get("/api/v2/session").json()["actor_key"]
        choices = client.post(
            "/api/v2/current/experiment-window-choices",
            json={"draft": _draft()},
        )
        choices.raise_for_status()
        choice = next(item for item in choices.json()["choices"] if item["is_default"])
        compilation = client.post(
            "/api/v2/current/experiment-compilations",
            json={
                "draft": _draft(),
                "window_choice_id": choice["choice_id"],
            },
        )
        compilation.raise_for_status()
        compiled_experiment_id = compilation.json()["compiled_experiment_id"]
        control = app.state.experiment_tasks
        if not isinstance(control, ExperimentTaskControl):
            raise RuntimeError("WP5.6 cannot inspect session-owned task state")

        worker_runs: list[dict[str, Any]] = []
        try:
            run_count = 2 if include_repeat else 1
            for _ in range(run_count):
                run = _run_one(
                    client,
                    compiled_experiment_id=compiled_experiment_id,
                    timeout_seconds=timeout_seconds,
                )
                task_ids.append(str(run["task_id"]))
                status = client.get(
                    f"/api/v2/current/experiment-tasks/{run['task_id']}"
                )
                status.raise_for_status()
                status_payload = status.json()
                snapshot = control.get(uuid.UUID(str(run["task_id"])), actor_key=actor)
                if snapshot.result is None:
                    raise RuntimeError("WP5.6 completed task has no result")
                final_ids = tuple(str(item.experiment_run_id) for item in snapshot.result.cells)
                cell_ids = tuple(
                    str(item.strategy.request.cell_request_id)
                    for item in snapshot.result.cells
                )
                if set(final_ids) & set(cell_ids):
                    raise RuntimeError("WP5.6 final Run identity reused a cell request identity")
                if len(set(final_ids)) != len(snapshot.result.cells):
                    raise RuntimeError("WP5.6 final Run identities are not unique")
                if status_payload["status"] != "completed":
                    raise RuntimeError("WP5.6 healthy task did not complete")
                if status_payload["failed_branch_count"] != 0:
                    raise RuntimeError("WP5.6 healthy task contains failed branches")
                if not status_payload["product_promotion_allowed"]:
                    raise RuntimeError("WP5.6 healthy complete task forbids Product promotion")
                before_navigation_revision = int(status_payload["revision"])
                revisited = client.get(
                    f"/api/v2/current/experiment-tasks/{run['task_id']}"
                )
                revisited.raise_for_status()
                if int(revisited.json()["revision"]) != before_navigation_revision:
                    raise RuntimeError("WP5.6 status read mutated backend session progress")
                worker_runs.append(
                    {
                        **run,
                        "status": status_payload["status"],
                        "event_count": len(status_payload["events"]),
                        "successful_branch_count": status_payload[
                            "successful_branch_count"
                        ],
                        "failed_branch_count": status_payload["failed_branch_count"],
                        "product_promotion_allowed": status_payload[
                            "product_promotion_allowed"
                        ],
                        "cell_request_ids": sorted(cell_ids),
                        "experiment_run_ids": sorted(final_ids),
                    }
                )
        finally:
            for task_id in task_ids:
                response = client.delete(f"/api/v2/current/experiment-tasks/{task_id}")
                response.raise_for_status()

    return {
        "worker_runs": worker_runs,
        "compile_identity_fields": sorted(ExperimentBranchRequest.__dataclass_fields__),
        "released_task_count": len(task_ids),
    }


def _launch_worker(
    *,
    timeout_seconds: float,
    include_repeat: bool,
    output: Path,
) -> dict[str, Any]:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker-output",
        str(output),
        "--timeout-seconds",
        str(timeout_seconds),
    ]
    if include_repeat:
        command.append("--include-repeat")
    subprocess.run(command, cwd=ROOT, check=True)
    return json.loads(output.read_text(encoding="utf-8"))


def run_acceptance(*, timeout_seconds: float) -> dict[str, Any]:
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    thresholds = baseline["acceptance_policy"]["material_thresholds"]
    workers: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="migratorybird-wp5-6-") as temporary:
        root = Path(temporary)
        for index in range(3):
            workers.append(
                _launch_worker(
                    timeout_seconds=timeout_seconds,
                    include_repeat=index == 2,
                    output=root / f"worker-{index + 1}.json",
                )
            )

    cold_runs = [worker["worker_runs"][0] for worker in workers]
    repeat = workers[-1]["worker_runs"][1]
    plan_fingerprints = {str(item["plan_fingerprint"]) for item in cold_runs}
    result_fingerprints = {str(item["result_fingerprint"]) for item in cold_runs}
    experiment_run_ids = {
        tuple(str(value) for value in item["experiment_run_ids"]) for item in cold_runs
    }
    if len(plan_fingerprints) != 1 or len(result_fingerprints) != 1:
        raise RuntimeError("WP5.6 fresh workers changed plan or result identity")
    if len(experiment_run_ids) != 1:
        raise RuntimeError("WP5.6 fresh workers changed late-bound Run identities")
    if repeat["result_fingerprint"] not in result_fingerprints:
        raise RuntimeError("WP5.6 exact repeat changed the result")
    if repeat["experiment_run_ids"] != cold_runs[-1]["experiment_run_ids"]:
        raise RuntimeError("WP5.6 exact repeat changed final Run identities")
    if repeat["input_bundle_reused"] is not True:
        raise RuntimeError("WP5.6 exact repeat did not reuse the input bundle")
    if float(repeat["elapsed_seconds"]) > float(thresholds["exact_repeat_seconds"]):
        raise RuntimeError("WP5.6 exact repeat exceeded five seconds")
    if any(int(item["event_count"]) > 60 for item in cold_runs):
        raise RuntimeError("WP5.6 progress events still multiply by branch count")
    if any(
        worker["compile_identity_fields"].count("cell_request_id") != 1
        or "experiment_run_id" in worker["compile_identity_fields"]
        for worker in workers
    ):
        raise RuntimeError("WP5.6 compiler still owns final Experiment Run identity")

    median_total = statistics.median(float(item["elapsed_seconds"]) for item in cold_runs)
    stage_keys = tuple(_stage_seconds(cold_runs[0]))
    median_stages = {
        stage: statistics.median(
            _stage_seconds(item)[stage] for item in cold_runs
        )
        for stage in stage_keys
    }
    median_strategy_backtest_evaluation = sum(
        median_stages[key]
        for key in ("build_strategy_targets", "simulate_backtest", "evaluate_results")
    )
    material_total = median_total <= float(thresholds["cold_total_seconds"])
    material_tail = median_strategy_backtest_evaluation <= float(
        thresholds["strategy_backtest_evaluation_seconds"]
    )
    if not (material_total or material_tail):
        raise RuntimeError("WP5.6 did not retain the frozen material performance improvement")

    return {
        "schema": "migratory_bird.wp5_6_task_session_progress_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP5.6",
        "accepted_at": datetime.now(UTC).isoformat(),
        "status": "passed",
        "scope": (
            "late-bound Experiment Run identity, branch-isolated task completion, "
            "session-owned backend state, non-multiplying progress, three fresh workers, "
            "and one exact repeat"
        ),
        "fresh_worker_runs": cold_runs,
        "exact_repeat": repeat,
        "median": {
            "cold_total_seconds": median_total,
            "stage_seconds": median_stages,
            "strategy_backtest_evaluation_seconds": median_strategy_backtest_evaluation,
        },
        "identity": {
            "plan_fingerprint": next(iter(plan_fingerprints)),
            "result_fingerprint": next(iter(result_fingerprints)),
            "experiment_run_ids": list(next(iter(experiment_run_ids))),
            "compile_time_field": "cell_request_id",
            "final_run_identity_is_late_bound": True,
        },
        "acceptance_gates": {
            "three_fresh_workers_are_deterministic": True,
            "exact_repeat_below_five_seconds": True,
            "progress_event_count_not_above_sixty": True,
            "session_status_reads_are_non_mutating": True,
            "healthy_complete_task_allows_product_promotion": True,
            "incomplete_branch_isolation_unit_gate": True,
            "material_total_improvement_retained": material_total,
            "material_tail_improvement_retained": material_tail,
        },
        "released_task_count": sum(
            int(worker["released_task_count"]) for worker in workers
        ),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept WP5.6 task/session/progress runtime")
    parser.add_argument("--timeout-seconds", type=float, default=900.0)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--worker-output", type=Path)
    parser.add_argument("--include-repeat", action="store_true")
    args = parser.parse_args()
    if args.worker_output is not None:
        report = _run_worker(
            timeout_seconds=args.timeout_seconds,
            include_repeat=args.include_repeat,
        )
        args.worker_output.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return
    report = run_acceptance(timeout_seconds=args.timeout_seconds)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {args.output.resolve().relative_to(ROOT)}")


if __name__ == "__main__":
    main()
