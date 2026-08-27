from __future__ import annotations

from style_rotation.factor.context_input_audit import audit_context_inputs


def test_formal_environment_without_vix_and_long_rates_reports_exact_four_blockers() -> None:
    coverage = audit_context_inputs(
        {
            "SPY.close_adj",
            "SPY.close_raw",
            "SPY.volume_provider_split_normalized",
            "RSP.close_adj",
            "FRED.DGS3MO",
            "eligible_universe.close_adj",
            "eligible_universe.log_return_1d",
        }
    )

    assert coverage.runnable_definition_count == 15
    assert coverage.blocked_definition_count == 4
    assert not coverage.complete
    blocked = {
        item.definition_id: item.missing_input_keys
        for item in coverage.definitions
        if not item.runnable
    }
    assert blocked == {
        "context.VIX_LOG_LEVEL": ("VIX.close_raw",),
        "context.VIX_RV21_VARIANCE_GAP": ("VIX.close_raw",),
        "context.YC_10Y3M_SLOPE": ("FRED.DGS10",),
        "context.YC_10Y2Y_SLOPE": ("FRED.DGS10", "FRED.DGS2"),
    }


def test_context_coverage_closes_only_when_all_frozen_inputs_exist() -> None:
    coverage = audit_context_inputs(
        {
            "SPY.close_adj",
            "SPY.close_raw",
            "SPY.volume_provider_split_normalized",
            "RSP.close_adj",
            "VIX.close_raw",
            "FRED.DGS10",
            "FRED.DGS3MO",
            "FRED.DGS2",
            "eligible_universe.close_adj",
            "eligible_universe.log_return_1d",
        }
    )

    assert coverage.complete
    assert coverage.runnable_definition_count == 19
