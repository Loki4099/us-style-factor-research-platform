"""Run end-to-end v0.24 acceptance for the reviewed mainland ETF pools."""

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

_CASES = (
    ("style_dynamic_10", "research_cn_etf_style9_plus_star1", None),
    ("style_strict_base_9", "research_cn_etf_style9_plus_star1", "cn:xshg:588000"),
    ("industry_dynamic_6", "research_cn_etf_industry6", None),
)


def main() -> int:
    arguments = _parser().parse_args()
    started = time.perf_counter()
    results = []
    with TestClient(create_app()) as client:
        for case_key, activation_channel, excluded_security_key in _CASES:
            results.append(
                _run_case(
                    client,
                    case_key=case_key,
                    activation_channel=activation_channel,
                    excluded_security_key=excluded_security_key,
                    expected_environment_key="cn_domestic_equity_etf_v1",
                    timeout_seconds=arguments.timeout_seconds,
                    emit_progress=not arguments.quiet,
                )
            )
    report = {
        "schema": "migratory_bird.cn_etf_research_acceptance.v0.24",
        "accepted_at": datetime.now(UTC).isoformat(),
        "status": "passed",
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "cases": results,
    }
    encoded = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if arguments.output is not None:
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(encoded, encoding="utf-8")
    if not arguments.quiet:
        print(encoded, end="")
    return 0


def _run_case(
    client: TestClient,
    *,
    case_key: str,
    activation_channel: str,
    excluded_security_key: str | None,
    expected_environment_key: str,
    timeout_seconds: float,
    emit_progress: bool,
) -> dict[str, Any]:
    draft = _draft(activation_channel)
    if excluded_security_key is not None:
        catalog = client.get(
            f"/api/v2/current/asset-pools/{activation_channel}/assets",
            params={"profile": "research_backtest"},
        )
        catalog.raise_for_status()
        selected = sorted(
            (
                item["security_sid"]
                for item in catalog.json()["items"]
                if item["security_key"] != excluded_security_key
            ),
            key=str,
        )
        if len(selected) != 9:
            raise RuntimeError("strict style acceptance did not resolve the expected base nine")
        draft["asset_selection"] = {"mode": "subset", "security_sids": selected}
    window = client.post(
        "/api/v2/current/experiment-window-choices",
        json={"draft": draft},
    )
    if not window.is_success:
        raise RuntimeError(
            f"CN ETF window resolution failed for {case_key}: "
            + json.dumps(window.json(), ensure_ascii=False, sort_keys=True)
        )
    choices = window.json()["choices"]
    choice = next(item for item in choices if item["is_default"])
    if choice["window"]["requested_end"] != choice["configuration_coverage_end"]:
        raise RuntimeError(
            f"CN ETF default window stopped before common data coverage for {case_key}: "
            f"{choice['window']['requested_end']} != "
            f"{choice['configuration_coverage_end']}"
        )
    compiled_response = client.post(
        "/api/v2/current/experiment-compilations",
        json={"draft": draft, "window_choice_id": choice["choice_id"]},
    )
    compiled_response.raise_for_status()
    compiled = compiled_response.json()
    environment_key = compiled["market_execution_environment_key"]
    if environment_key != expected_environment_key:
        raise RuntimeError("ETF experiment resolved the wrong market environment")
    task_response = client.post(
        "/api/v2/current/experiment-tasks",
        json={
            "compiled_experiment_id": compiled["compiled_experiment_id"],
            "idempotency_key": str(uuid.uuid4()),
        },
    )
    task_response.raise_for_status()
    task_id = task_response.json()["task_id"]
    deadline = time.monotonic() + timeout_seconds
    last_revision = -1
    observations = []
    while True:
        response = client.get(f"/api/v2/current/experiment-tasks/{task_id}")
        response.raise_for_status()
        snapshot = response.json()
        if snapshot["revision"] != last_revision:
            observations.append(
                {
                    "revision": snapshot["revision"],
                    "status": snapshot["status"],
                    "stage": snapshot["current_stage"],
                    "completed_stage_count": snapshot["completed_stage_count"],
                    "total_stage_count": snapshot["total_stage_count"],
                }
            )
            if emit_progress:
                print(json.dumps({"case": case_key, **observations[-1]}), flush=True)
            last_revision = snapshot["revision"]
        if snapshot["status"] in {"completed", "incomplete", "failed", "cancelled"}:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError(f"CN ETF acceptance timed out: {case_key}")
        time.sleep(0.25)
    if snapshot["status"] != "completed":
        detail_response = client.get(
            f"/api/v2/current/experiment-tasks/{task_id}/detail"
        )
        detail_response.raise_for_status()
        raise RuntimeError(
            f"CN ETF acceptance ended as {snapshot['status']}: "
            + json.dumps(detail_response.json(), ensure_ascii=False, sort_keys=True)
        )
    result_response = client.get(
        f"/api/v2/current/experiment-tasks/{task_id}/result",
        params={"max_points": 32},
    )
    result_response.raise_for_status()
    result = result_response.json()
    schedules = sorted({item["schedule_key"] for item in result["branches"]})
    if schedules != ["monthly", "weekly"] or len(result["branches"]) != 4:
        raise RuntimeError("CN ETF acceptance lost a schedule or cost branch")
    client.delete(f"/api/v2/current/experiment-tasks/{task_id}").raise_for_status()
    return {
        "case_key": case_key,
        "activation_channel": activation_channel,
        "asset_selection_mode": draft["asset_selection"]["mode"],
        "selected_asset_count": choice["selected_security_count"],
        "eligibility_algorithm_key": choice["eligibility_algorithm_key"],
        "market_execution_environment_key": environment_key,
        "legal_window_start": choice["window"]["requested_start"],
        "legal_window_end": choice["window"]["requested_end"],
        "input_history_start": choice["window"]["input_history_start"],
        "branch_count": len(result["branches"]),
        "schedules": schedules,
        "progress": observations,
    }


def _draft(activation_channel: str) -> dict[str, Any]:
    return {
        "profile": "research_backtest",
        "activation_channel": activation_channel,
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
                "strategy_variant_key": "cross_section_rank_top_k_etf",
                "strategy_preset_key": "k3",
                "schedules": ["weekly", "monthly"],
                "research_mode": "exploratory",
                "defense_variant_key": "none",
            }
        ],
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout-seconds", type=float, default=900.0)
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("reports/v0.24/cn-etf-research-acceptance.v0.24.json"),
    )
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
