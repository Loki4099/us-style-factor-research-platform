"""Prove that the canonical OHLCV Factor package runs across v0.24 assets."""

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

_FACTOR_ID = "xs.XS003_MOM_12_7"
_CASES = (
    (
        "us_sp500_stock",
        "research_us_stock_sp500_historical",
        "cross_section_rank_top_k_large_cap",
        "k20",
        "us_sp500_stock_v1",
    ),
    (
        "us_etf",
        "research_us_etf_exact20",
        "cross_section_rank_top_k_etf",
        "k3",
        "us_etf_v1",
    ),
    (
        "cn_etf",
        "research_cn_etf_style9_plus_star1",
        "cross_section_rank_top_k_etf",
        "k3",
        "cn_domestic_equity_etf_v1",
    ),
)


def _draft(
    activation_channel: str,
    strategy_variant_key: str,
    strategy_preset_key: str,
) -> dict[str, Any]:
    return {
        "profile": "research_backtest",
        "activation_channel": activation_channel,
        "asset_selection": {"mode": "all_pool", "security_sids": []},
        "signals": [
            {
                "selection_key": "signal_1",
                "definition_id": _FACTOR_ID,
                "transforms": [{"transform": "signed_view", "direction": 1}],
                "broadcast_context": False,
            }
        ],
        "models": [
            {
                "selection_key": "model_1",
                "family_key": "single_signal_identity",
                "ordered_signal_selection_keys": ["signal_1"],
                "target_key": None,
                "training_preset_key": None,
                "dimension_keys": [],
            }
        ],
        "strategies": [
            {
                "selection_key": "strategy_1",
                "model_selection_key": "model_1",
                "strategy_variant_key": strategy_variant_key,
                "strategy_preset_key": strategy_preset_key,
                "schedules": ["weekly", "monthly"],
                "research_mode": "exploratory",
                "defense_variant_key": "none",
            }
        ],
    }


def _run_case(
    client: TestClient,
    *,
    case_key: str,
    activation_channel: str,
    strategy_variant_key: str,
    strategy_preset_key: str,
    expected_environment_key: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    started = time.perf_counter()
    draft = _draft(
        activation_channel,
        strategy_variant_key,
        strategy_preset_key,
    )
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
        json={"draft": draft, "window_choice_id": choice["choice_id"]},
    )
    compiled_response.raise_for_status()
    compiled = compiled_response.json()
    if compiled["market_execution_environment_key"] != expected_environment_key:
        raise RuntimeError(f"{case_key} resolved the wrong execution environment")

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
    snapshot: dict[str, Any]
    while True:
        response = client.get(f"/api/v2/current/experiment-tasks/{task_id}")
        response.raise_for_status()
        snapshot = response.json()
        if snapshot["status"] in {"completed", "incomplete", "failed", "cancelled"}:
            break
        if time.monotonic() >= deadline:
            raise TimeoutError(f"factor neutrality acceptance timed out: {case_key}")
        time.sleep(0.25)
    if snapshot["status"] != "completed":
        detail = client.get(f"/api/v2/current/experiment-tasks/{task_id}/detail")
        detail.raise_for_status()
        raise RuntimeError(
            f"factor neutrality acceptance failed for {case_key}: "
            + json.dumps(detail.json(), ensure_ascii=False, sort_keys=True)
        )
    result_response = client.get(
        f"/api/v2/current/experiment-tasks/{task_id}/result",
        params={"max_points": 8},
    )
    result_response.raise_for_status()
    result = result_response.json()
    schedules = sorted({branch["schedule_key"] for branch in result["branches"]})
    if schedules != ["monthly", "weekly"] or len(result["branches"]) != 4:
        raise RuntimeError(f"{case_key} lost a schedule or cost branch")
    client.delete(f"/api/v2/current/experiment-tasks/{task_id}").raise_for_status()
    return {
        "case_key": case_key,
        "activation_channel": activation_channel,
        "asset_count": choice["selected_security_count"],
        "factor_definition_id": _FACTOR_ID,
        "market_execution_environment_key": expected_environment_key,
        "legal_window_start": choice["window"]["requested_start"],
        "legal_window_end": choice["window"]["requested_end"],
        "branch_count": len(result["branches"]),
        "schedules": schedules,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout-seconds", type=float, default=900.0)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(
            "reports/v0.24/factor-asset-neutrality-acceptance.v0.24.json"
        ),
    )
    arguments = parser.parse_args()
    started = time.perf_counter()
    client = TestClient(create_app())
    try:
        resolutions = {
            asset_type: client.post(
                "/api/v2/current/factor-selections/resolve",
                json={"asset_type": asset_type, "definition_ids": [_FACTOR_ID]},
            )
            for asset_type in ("stock", "etf")
        }
        for asset_type, response in resolutions.items():
            response.raise_for_status()
            payload = response.json()
            if (
                [item["definition_id"] for item in payload["items"]] != [_FACTOR_ID]
                or payload["missing_definition_ids"]
            ):
                raise RuntimeError(f"{asset_type} did not resolve {_FACTOR_ID}")
        cases = [
            _run_case(
                client,
                case_key=case_key,
                activation_channel=activation_channel,
                strategy_variant_key=strategy_variant_key,
                strategy_preset_key=strategy_preset_key,
                expected_environment_key=expected_environment_key,
                timeout_seconds=arguments.timeout_seconds,
            )
            for (
                case_key,
                activation_channel,
                strategy_variant_key,
                strategy_preset_key,
                expected_environment_key,
            ) in _CASES
        ]
    finally:
        client.close()
    report = {
        "schema": "migratory_bird.factor_asset_neutrality_acceptance.v0.24",
        "accepted_at": datetime.now(UTC).isoformat(),
        "status": "passed",
        "factor_definition_id": _FACTOR_ID,
        "elapsed_seconds": round(time.perf_counter() - started, 3),
        "cases": cases,
    }
    encoded = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    arguments.output.parent.mkdir(parents=True, exist_ok=True)
    arguments.output.write_text(encoded, encoding="utf-8")
    print(encoded, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
