from __future__ import annotations

import argparse
import hashlib
import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from accept_v024_research_runtime import _draft
from fastapi.testclient import TestClient

from style_rotation.api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp4-experiment-operations.v0.24.json"


def _run_one(
    client: TestClient,
    *,
    actor: str,
    compiled_experiment_id: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    started = time.perf_counter()
    submitted = client.post(
        "/api/v2/current/experiment-tasks",
        json={
            "researcher_id": actor,
            "compiled_experiment_id": compiled_experiment_id,
            "idempotency_key": str(uuid.uuid4()),
        },
    )
    submitted.raise_for_status()
    task_id = submitted.json()["task_id"]
    deadline = time.monotonic() + timeout_seconds
    while True:
        response = client.get(f"/api/v2/current/experiment-tasks/{task_id}")
        response.raise_for_status()
        snapshot = response.json()
        if snapshot["status"] in {"completed", "failed", "cancelled"}:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError(f"v0.24 WP4.5 acceptance timed out for task {task_id}")
        time.sleep(0.25)
    if snapshot["status"] != "completed":
        raise RuntimeError(
            f"v0.24 WP4.5 task ended as {snapshot['status']}: "
            f"{snapshot.get('error_summary')}"
        )
    result_response = client.get(
        f"/api/v2/current/experiment-tasks/{task_id}/result?max_points=16"
    )
    result_response.raise_for_status()
    result = result_response.json()
    schedules = sorted({branch["schedule_key"] for branch in result["branches"]})
    if schedules != ["monthly", "weekly"] or len(result["branches"]) != 4:
        raise RuntimeError("WP4.5 acceptance lost a schedule or cost branch")
    if len(snapshot["stage_diagnostics"]) != 10:
        raise RuntimeError("WP4.5 acceptance did not expose all stage diagnostics")
    return {
        "task_id": task_id,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "plan_fingerprint": result["plan_fingerprint"],
        "result_fingerprint": hashlib.sha256(
            json.dumps(
                result["branches"],
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest(),
        "input_bundle_reused": snapshot["input_bundle_reused"],
        "input_load_elapsed_seconds": snapshot["input_load_elapsed_seconds"],
        "attempt_count": snapshot["attempt_count"],
        "maximum_attempts": snapshot["maximum_attempts"],
        "revision": snapshot["revision"],
        "stage_diagnostics": snapshot["stage_diagnostics"],
        "schedules": schedules,
        "branch_count": len(result["branches"]),
    }


def run_acceptance(*, timeout_seconds: float) -> dict[str, Any]:
    task_ids: list[str] = []
    with TestClient(create_app()) as client:
        actor = client.get("/api/v2/session").json()["actor_key"]
        draft = _draft()
        choices = client.post(
            "/api/v2/current/experiment-window-choices",
            json={"researcher_id": actor, "draft": draft},
        )
        choices.raise_for_status()
        choice = next(item for item in choices.json()["choices"] if item["is_default"])
        compilation = client.post(
            "/api/v2/current/experiment-compilations",
            json={
                "researcher_id": actor,
                "draft": draft,
                "window_choice_id": choice["choice_id"],
            },
        )
        compilation.raise_for_status()
        compiled_experiment_id = compilation.json()["compiled_experiment_id"]
        runs = []
        try:
            for _ in range(2):
                run = _run_one(
                    client,
                    actor=actor,
                    compiled_experiment_id=compiled_experiment_id,
                    timeout_seconds=timeout_seconds,
                )
                task_ids.append(run["task_id"])
                runs.append(run)
                print(json.dumps(run, sort_keys=True), flush=True)
            if runs[0]["input_bundle_reused"] is not False:
                raise RuntimeError("cold WP4.5 run unexpectedly reported input reuse")
            if runs[1]["input_bundle_reused"] is not True:
                raise RuntimeError("exact repeated WP4.5 run did not reuse its input bundle")
            if runs[0]["plan_fingerprint"] != runs[1]["plan_fingerprint"]:
                raise RuntimeError("repeated WP4.5 run changed the compiled plan")
            if runs[0]["result_fingerprint"] != runs[1]["result_fingerprint"]:
                raise RuntimeError("repeated WP4 run changed the experiment result")
        finally:
            for task_id in task_ids:
                response = client.delete(f"/api/v2/current/experiment-tasks/{task_id}")
                response.raise_for_status()
    return {
        "schema": "migratory_bird.wp4_experiment_operations_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "accepted_at": datetime.now(UTC).isoformat(),
        "status": "passed",
        "runs": runs,
        "task_release_count": len(task_ids),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the WP4.5 experiment operations acceptance")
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
