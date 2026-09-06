from __future__ import annotations

import argparse
import hashlib
import json
import time
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from accept_v024_research_runtime import _draft
from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.experiment.session import ExperimentTaskControl

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp5-3-model-engine-live.v0.24.json"


def run_benchmark(*, timeout_seconds: float) -> dict[str, Any]:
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
                if snapshot["status"] in {"completed", "incomplete", "failed", "cancelled"}:
                    break
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"v0.24 Model benchmark timed out for task {task_id}")
                time.sleep(0.25)
            if snapshot["status"] != "completed":
                raise RuntimeError(
                    f"v0.24 Model benchmark ended as {snapshot['status']}: "
                    f"{snapshot.get('error_summary')}"
                )
            detail_response = client.get(
                f"/api/v2/current/experiment-tasks/{task_id}/detail"
            )
            detail_response.raise_for_status()
            detail = detail_response.json()
            control = app.state.experiment_tasks
            if not isinstance(control, ExperimentTaskControl):
                raise RuntimeError("v0.24 Model benchmark cannot inspect task control")
            internal = control.get(uuid.UUID(task_id), actor_key=actor)
            if internal.result is None:
                raise RuntimeError("v0.24 Model benchmark has no internal pipeline result")
            api_result_response = client.get(
                f"/api/v2/current/experiment-tasks/{task_id}/result?max_points=16"
            )
            api_result_response.raise_for_status()
            api_result = api_result_response.json()
            return {
                "schema": "migratory_bird.wp5_3_model_engine_live_benchmark.v0.24",
                "release_key": "MigratoryBird-v0.24",
                "recorded_at": datetime.now(UTC).isoformat(),
                "elapsed_seconds": round(time.perf_counter() - started, 6),
                "plan_fingerprint": internal.result.plan_fingerprint,
                "result_fingerprint": hashlib.sha256(
                    json.dumps(
                        api_result["branches"], sort_keys=True, separators=(",", ":")
                    ).encode("utf-8")
                ).hexdigest(),
                "input_bundle_reused": detail["input_bundle_reused"],
                "stage_seconds": {
                    item["stage_key"]: item["elapsed_seconds"]
                    for item in detail["stage_diagnostics"]
                },
                "models": [
                    {
                        "model_member_id": item.request.model_member_id,
                        "family_key": item.request.family_key,
                        "training_preset_key": item.request.training_preset_key,
                        "training_context_id": str(
                            item.training_context.training_context_id
                        ),
                        "score_fingerprint": item.score_fingerprint,
                        "score_row_count": len(item.scores),
                        "stats": asdict(item.stats),
                    }
                    for item in internal.result.models
                ],
            }
        finally:
            response = client.delete(f"/api/v2/current/experiment-tasks/{task_id}")
            response.raise_for_status()


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark the live v0.24 Model engine")
    parser.add_argument("--timeout-seconds", type=float, default=900.0)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_benchmark(timeout_seconds=args.timeout_seconds)
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")


if __name__ == "__main__":
    main()
