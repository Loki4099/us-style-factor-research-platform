from __future__ import annotations

import argparse
import cProfile
import hashlib
import json
import pstats
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from accept_v024_research_runtime import _draft  # type: ignore[import-not-found]
from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.experiment.run_context import ResolvedRunContext
from style_rotation.experiment.schedule import DecisionSchedule
from style_rotation.experiment.session import ExperimentTaskControl
from style_rotation.model.runtime import ModelRuntimeResult
from style_rotation.strategy.runtime import (
    StrategyRunRequest,
    StrategyRuntime,
    StrategyRuntimeResult,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = (
    ROOT / "reports" / "v0.24" / "wp5-4-strategy-engine-live.v0.24.json"
)


def _profiled_method(
    profiles: list[dict[str, object]],
) -> Callable[
    [
        StrategyRuntime,
        ResolvedRunContext,
        ModelRuntimeResult,
        DecisionSchedule,
        StrategyRunRequest,
    ],
    StrategyRuntimeResult,
]:
    original = StrategyRuntime.build_targets

    def profiled(
        runtime: StrategyRuntime,
        context: ResolvedRunContext,
        model: ModelRuntimeResult,
        schedule: DecisionSchedule,
        request: StrategyRunRequest,
    ) -> StrategyRuntimeResult:
        profiler = cProfile.Profile()
        result = profiler.runcall(original, runtime, context, model, schedule, request)
        stats = pstats.Stats(profiler)
        entries = []
        raw_stats = cast(
            dict[tuple[str, int, str], tuple[int, int, float, float, Any]],
            getattr(stats, "stats"),  # noqa: B009
        )
        for (filename, line, function), values in raw_stats.items():
            primitive_calls, total_calls, own_seconds, cumulative_seconds, _callers = values
            entries.append(
                {
                    "function": function,
                    "file": str(Path(filename).resolve().relative_to(ROOT)).replace(
                        "\\", "/"
                    )
                    if Path(filename).resolve().is_relative_to(ROOT)
                    else filename,
                    "line": line,
                    "primitive_calls": primitive_calls,
                    "total_calls": total_calls,
                    "own_seconds": own_seconds,
                    "cumulative_seconds": cumulative_seconds,
                }
            )
        entries.sort(
            key=lambda item: cast(float, item["cumulative_seconds"]), reverse=True
        )
        profiles.append(
            {
                "schedule_key": result.schedule.schedule_key,
                "decision_count": len(result.decisions),
                "target_row_count": len(result.targets),
                "target_fingerprint": result.target_fingerprint,
                "stats": asdict(result.stats),
                "top_cumulative_functions": entries[:40],
            }
        )
        return result

    return profiled


def run_benchmark(*, timeout_seconds: float) -> dict[str, Any]:
    profiles: list[dict[str, object]] = []
    original = StrategyRuntime.build_targets
    StrategyRuntime.build_targets = _profiled_method(profiles)  # type: ignore[method-assign,assignment]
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
                    "compiled_experiment_id": compilation.json()[
                        "compiled_experiment_id"
                    ],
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
                        raise TimeoutError(
                            f"v0.24 Strategy benchmark timed out for task {task_id}"
                        )
                    time.sleep(0.25)
                if snapshot["status"] != "completed":
                    raise RuntimeError(
                        f"v0.24 Strategy benchmark ended as {snapshot['status']}: "
                        f"{snapshot.get('error_summary')}"
                    )
                detail_response = client.get(
                    f"/api/v2/current/experiment-tasks/{task_id}/detail"
                )
                detail_response.raise_for_status()
                detail = detail_response.json()
                control = app.state.experiment_tasks
                if not isinstance(control, ExperimentTaskControl):
                    raise RuntimeError("v0.24 Strategy benchmark cannot inspect task control")
                internal = control.get(uuid.UUID(task_id), actor_key=actor)
                if internal.result is None:
                    raise RuntimeError("v0.24 Strategy benchmark has no pipeline result")
                api_response = client.get(
                    f"/api/v2/current/experiment-tasks/{task_id}/result?max_points=16"
                )
                api_response.raise_for_status()
                api_result = api_response.json()
                return {
                    "schema": "migratory_bird.wp5_4_strategy_engine_profile.v0.24",
                    "release_key": "MigratoryBird-v0.24",
                    "recorded_at": datetime.now(UTC).isoformat(),
                    "elapsed_seconds": round(time.perf_counter() - started, 6),
                    "plan_fingerprint": internal.result.plan_fingerprint,
                    "result_fingerprint": hashlib.sha256(
                        json.dumps(
                            api_result["branches"],
                            sort_keys=True,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    ).hexdigest(),
                    "stage_seconds": {
                        item["stage_key"]: item["elapsed_seconds"]
                        for item in detail["stage_diagnostics"]
                    },
                    "profiles": profiles,
                }
            finally:
                response = client.delete(f"/api/v2/current/experiment-tasks/{task_id}")
                response.raise_for_status()
    finally:
        StrategyRuntime.build_targets = original  # type: ignore[method-assign]


def main() -> None:
    parser = argparse.ArgumentParser(description="Profile the live v0.24 Strategy engine")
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
