from __future__ import annotations

from style_rotation.experiment.admission import structural_admission_v2
from style_rotation.runtime.admission import StructuralEstimate, structural_admission


def _estimate(inputs: int) -> StructuralEstimate:
    return StructuralEstimate(
        explicit_stage3_inputs=inputs,
        feature_occurrences=inputs,
        ancestor_occurrences=0,
        graph_edges=0,
        aggregation_candidates=1,
        aggregation_instances=1,
        strategy_candidates=1,
        defense_candidates=1,
        strategy_branches=1,
        backtest_cells=2,
        work_items=inputs + 3,
    )


def test_v023_admission_accepts_full_stock_pack_without_changing_v022_policy() -> None:
    assert structural_admission(_estimate(196))["state"] == "rejected"
    assert structural_admission_v2(_estimate(196))["state"] == "accepted"
    assert structural_admission_v2(_estimate(257))["state"] == "rejected"
