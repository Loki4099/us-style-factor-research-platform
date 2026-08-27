from __future__ import annotations

from style_rotation.runtime.admission import ADMISSION_LIMITS, StructuralEstimate

POLICY_ID = "v023-factor-library-policy-v0.23.0"
V023_ADMISSION_LIMITS = {
    **ADMISSION_LIMITS,
    "explicit_stage3_inputs": 256,
}


def structural_admission_v2(estimate: StructuralEstimate) -> dict[str, object]:
    values = {
        "explicit_stage3_inputs": estimate.explicit_stage3_inputs,
        "feature_occurrences": estimate.feature_occurrences,
        "ancestor_occurrences": estimate.ancestor_occurrences,
        "graph_edges": estimate.graph_edges,
        "aggregation_candidates": estimate.aggregation_candidates,
        "strategy_candidates": estimate.strategy_candidates,
        "defense_candidates": estimate.defense_candidates,
        "strategy_branches": estimate.strategy_branches,
        "backtest_cells": estimate.backtest_cells,
        "work_items": estimate.work_items,
    }
    checks = tuple(
        {
            "resource_key": key,
            "estimated": value,
            "limit": V023_ADMISSION_LIMITS[key],
            "status": "accepted" if value <= V023_ADMISSION_LIMITS[key] else "rejected",
        }
        for key, value in values.items()
    )
    rejected = tuple(
        f"resource_limit_exceeded:{item['resource_key']}"
        for item in checks
        if item["status"] == "rejected"
    )
    return {
        "policy_id": POLICY_ID,
        "state": "rejected" if rejected else "accepted",
        "estimates": {**values, "aggregation_instances": estimate.aggregation_instances},
        "checks": checks,
        "reason_codes": rejected,
    }
