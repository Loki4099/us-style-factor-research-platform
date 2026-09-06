from __future__ import annotations

import argparse
import cProfile
import hashlib
import json
import pstats
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from accept_v024_research_runtime import _draft  # type: ignore[import-not-found]
from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.experiment.backtest_runtime import (
    BacktestRunRequest,
    BacktestRuntime,
    BacktestRuntimeResult,
)
from style_rotation.experiment.evaluation_runtime import (
    EvaluationRuntime,
    EvaluationRuntimeResult,
)
from style_rotation.experiment.run_context import ResolvedRunInputs
from style_rotation.experiment.session import ExperimentTaskControl
from style_rotation.strategy.defense import RelativeStrengthDefenseResult
from style_rotation.strategy.runtime import StrategyRuntimeResult

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = (
    ROOT / "reports" / "v0.24" / "wp5-5-backtest-evaluation-before.v0.24.json"
)


def _profile_entries(profiler: cProfile.Profile) -> list[dict[str, object]]:
    stats = pstats.Stats(profiler)
    raw_stats = cast(
        dict[tuple[str, int, str], tuple[int, int, float, float, Any]],
        getattr(stats, "stats"),  # noqa: B009
    )
    entries: list[dict[str, object]] = []
    for (filename, line, function), values in raw_stats.items():
        primitive_calls, total_calls, own_seconds, cumulative_seconds, _callers = values
        resolved = Path(filename).resolve()
        entries.append(
            {
                "function": function,
                "file": (
                    str(resolved.relative_to(ROOT)).replace("\\", "/")
                    if resolved.is_relative_to(ROOT)
                    else filename
                ),
                "line": line,
                "primitive_calls": primitive_calls,
                "total_calls": total_calls,
                "own_seconds": own_seconds,
                "cumulative_seconds": cumulative_seconds,
            }
        )
    entries.sort(key=lambda item: cast(float, item["cumulative_seconds"]), reverse=True)
    return entries[:50]


def _profiled_backtest(
    profiles: list[dict[str, object]],
) -> Callable[..., BacktestRuntimeResult]:
    original = BacktestRuntime.run

    def profiled(
        runtime: BacktestRuntime,
        inputs: ResolvedRunInputs,
        strategy: StrategyRuntimeResult,
        request: BacktestRunRequest,
        defense: RelativeStrengthDefenseResult | None = None,
    ) -> BacktestRuntimeResult:
        profiler = cProfile.Profile()
        result = profiler.runcall(original, runtime, inputs, strategy, request, defense)
        profiles.append(
            {
                "schedule_key": strategy.schedule.schedule_key,
                "cost_profile_key": request.cost_profile_key,
                "session_count": result.stats.session_count,
                "trade_count": result.stats.trade_count,
                "gross_path_reused": result.stats.gross_path_reused,
                "top_cumulative_functions": _profile_entries(profiler),
            }
        )
        return result

    return profiled


def _profiled_evaluation(
    profiles: list[dict[str, object]],
) -> Callable[..., EvaluationRuntimeResult]:
    original = EvaluationRuntime.evaluate

    def profiled(
        runtime: EvaluationRuntime,
        inputs: ResolvedRunInputs,
        backtest: BacktestRuntimeResult,
    ) -> EvaluationRuntimeResult:
        profiler = cProfile.Profile()
        result = profiler.runcall(original, runtime, inputs, backtest)
        profiles.append(
            {
                "schedule_key": backtest.strategy.schedule.schedule_key,
                "cost_profile_key": backtest.request.cost_profile_key,
                "metric_count": len(result.metrics),
                "top_cumulative_functions": _profile_entries(profiler),
            }
        )
        return result

    return profiled


def run_benchmark(*, timeout_seconds: float) -> dict[str, Any]:
    backtest_profiles: list[dict[str, object]] = []
    evaluation_profiles: list[dict[str, object]] = []
    original_backtest = BacktestRuntime.run
    original_evaluation = EvaluationRuntime.evaluate
    BacktestRuntime.run = _profiled_backtest(backtest_profiles)  # type: ignore[method-assign]
    EvaluationRuntime.evaluate = _profiled_evaluation(evaluation_profiles)  # type: ignore[method-assign]
    try:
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
            started = time.perf_counter()
            submission = client.post(
                "/api/v2/current/experiment-tasks",
                json={
                    "compiled_experiment_id": compilation.json()["compiled_experiment_id"],
                    "idempotency_key": str(uuid.uuid4()),
                },
            )
            submission.raise_for_status()
            task_id = submission.json()["task_id"]
            deadline = time.monotonic() + timeout_seconds
            try:
                while True:
                    response = client.get(f"/api/v2/current/experiment-tasks/{task_id}")
                    response.raise_for_status()
                    snapshot = response.json()
                    if snapshot["status"] in {
                        "completed",
                        "incomplete",
                        "failed",
                        "cancelled",
                    }:
                        break
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"WP5.5 profiler timed out for task {task_id}")
                    time.sleep(0.25)
                if snapshot["status"] != "completed":
                    raise RuntimeError(
                        f"WP5.5 profiler ended as {snapshot['status']}: "
                        f"{snapshot.get('error_summary')}"
                    )
                detail_response = client.get(
                    f"/api/v2/current/experiment-tasks/{task_id}/detail"
                )
                detail_response.raise_for_status()
                detail = detail_response.json()
                control = app.state.experiment_tasks
                if not isinstance(control, ExperimentTaskControl):
                    raise RuntimeError("WP5.5 profiler cannot inspect task control")
                internal = control.get(uuid.UUID(task_id), actor_key=actor)
                if internal.result is None:
                    raise RuntimeError("WP5.5 profiler has no pipeline result")
                api_response = client.get(
                    f"/api/v2/current/experiment-tasks/{task_id}/result?max_points=16"
                )
                api_response.raise_for_status()
                return {
                    "schema": "migratory_bird.wp5_5_backtest_evaluation_profile.v0.24",
                    "release_key": "MigratoryBird-v0.24",
                    "recorded_at": datetime.now(UTC).isoformat(),
                    "elapsed_seconds": round(time.perf_counter() - started, 6),
                    "plan_fingerprint": internal.result.plan_fingerprint,
                    "result_fingerprint": hashlib.sha256(
                        json.dumps(
                            api_response.json()["branches"],
                            sort_keys=True,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest(),
                    "stage_seconds": {
                        item["stage_key"]: item["elapsed_seconds"]
                        for item in detail["stage_diagnostics"]
                    },
                    "backtest_profiles": backtest_profiles,
                    "evaluation_profiles": evaluation_profiles,
                }
            finally:
                response = client.delete(f"/api/v2/current/experiment-tasks/{task_id}")
                response.raise_for_status()
    finally:
        BacktestRuntime.run = original_backtest  # type: ignore[method-assign]
        EvaluationRuntime.evaluate = original_evaluation  # type: ignore[method-assign]


def main() -> None:
    parser = argparse.ArgumentParser(description="Profile WP5.5 backtest and evaluation")
    parser.add_argument("--timeout-seconds", type=float, default=900.0)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_benchmark(timeout_seconds=args.timeout_seconds)
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(encoded, encoding="utf-8")
    print(f"wrote {args.output.resolve().relative_to(ROOT)}")


if __name__ == "__main__":
    main()
