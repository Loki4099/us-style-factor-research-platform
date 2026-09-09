from __future__ import annotations

import argparse
import json
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from style_rotation.api.app import create_app


def _draft() -> dict[str, Any]:
    return {
        "profile": "research_backtest",
        "activation_channel": "research_us_stock_sp500_historical",
        "asset_selection": {"mode": "all_pool", "security_sids": []},
        "signals": [
            {
                "selection_key": "signal_1",
                "definition_id": "core.total_return.w20",
                "transforms": [{"transform": "signed_view", "direction": 1}],
                "broadcast_context": False,
            }
        ],
        "models": [
            {
                "selection_key": "model_1",
                "family_key": "ridge_cross_sectional_regression",
                "ordered_signal_selection_keys": ["signal_1"],
                "target_key": "forward_rank_h21",
                "training_preset_key": "expanding_daily_ridge_alpha1_standardized_v2",
                "dimension_keys": [],
            }
        ],
        "strategies": [
            {
                "selection_key": "strategy_1",
                "model_selection_key": "model_1",
                "strategy_variant_key": "cross_section_rank_top_k_large_cap",
                "strategy_preset_key": "k10",
                "schedules": ["weekly", "monthly"],
                "research_mode": "exploratory",
                "defense_variant_key": "none",
            }
        ],
    }


def run_acceptance(*, timeout_seconds: float) -> dict[str, Any]:
    started = time.perf_counter()
    observed: list[dict[str, Any]] = []
    task_id = ""
    with TestClient(create_app()) as client:
        draft = _draft()
        window_response = client.post(
            "/api/v2/current/experiment-window-choices",
            json={"draft": draft},
        )
        window_response.raise_for_status()
        choice = next(
            item for item in window_response.json()["choices"] if item["is_default"]
        )
        compiled_response = client.post(
            "/api/v2/current/experiment-compilations",
            json={
                "draft": draft,
                "window_choice_id": choice["choice_id"],
            },
        )
        compiled_response.raise_for_status()
        compiled = compiled_response.json()
        task_response = client.post(
            "/api/v2/current/experiment-tasks",
            json={
                "compiled_experiment_id": compiled["compiled_experiment_id"],
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        task_response.raise_for_status()
        task_id = task_response.json()["task_id"]
        last_revision = -1
        deadline = time.monotonic() + timeout_seconds
        while True:
            snapshot_response = client.get(f"/api/v2/current/experiment-tasks/{task_id}")
            snapshot_response.raise_for_status()
            snapshot = snapshot_response.json()
            if snapshot["revision"] != last_revision:
                elapsed = round(time.perf_counter() - started, 3)
                observed.append(
                    {
                        "elapsed_seconds": elapsed,
                        "revision": snapshot["revision"],
                        "status": snapshot["status"],
                        "stage": snapshot["current_stage"],
                        "completed_stage_count": snapshot["completed_stage_count"],
                        "total_stage_count": snapshot["total_stage_count"],
                    }
                )
                print(json.dumps(observed[-1], sort_keys=True), flush=True)
                last_revision = snapshot["revision"]
            if snapshot["status"] in {"completed", "incomplete", "failed", "cancelled"}:
                break
            if time.monotonic() >= deadline:
                raise TimeoutError(f"v0.24 acceptance timed out for task {task_id}")
            time.sleep(0.25)
        if snapshot["status"] != "completed":
            detail_response = client.get(
                f"/api/v2/current/experiment-tasks/{task_id}/detail"
            )
            detail_response.raise_for_status()
            raise RuntimeError(
                f"v0.24 acceptance task ended as {snapshot['status']}: "
                + json.dumps(detail_response.json(), sort_keys=True)
            )
        result_response = client.get(
            f"/api/v2/current/experiment-tasks/{task_id}/result?max_points=32"
        )
        result_response.raise_for_status()
        result = result_response.json()
        branches = result["branches"]
        schedules = sorted({branch["schedule_key"] for branch in branches})
        costs = sorted({branch["cost_profile_key"] for branch in branches})
        if schedules != ["monthly", "weekly"] or len(branches) != 4:
            raise RuntimeError("v0.24 acceptance did not return both schedules and cost branches")
        released = client.delete(f"/api/v2/current/experiment-tasks/{task_id}")
        released.raise_for_status()
        return {
            "schema": "migratory_bird.wp3-research-runtime-acceptance.v0.24",
            "accepted_at": datetime.now(UTC).isoformat(),
            "status": "passed",
            "elapsed_seconds": round(time.perf_counter() - started, 3),
            "asset_pool_revision_id": result["asset_pool_revision_id"],
            "requested_start": result["requested_start"],
            "requested_end": result["requested_end"],
            "plan_fingerprint": result["plan_fingerprint"],
            "branch_count": len(branches),
            "schedules": schedules,
            "cost_profiles": costs,
            "progress_revisions": observed,
            "task_released": True,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the WP3 v0.24 production acceptance")
    parser.add_argument("--timeout-seconds", type=float, default=900.0)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = run_acceptance(timeout_seconds=args.timeout_seconds)
    encoded = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")


if __name__ == "__main__":
    main()
