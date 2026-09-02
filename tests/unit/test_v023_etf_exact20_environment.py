from __future__ import annotations

from pathlib import Path

import pytest

from style_rotation.data.consumer.runtime_guard import validate_exact20_runtime_binding
from style_rotation.data.etf.canonical import DATASET_KEY

WEEKLY_COHORT_KEY = "us_etf_exact20_weekly"
MONTHLY_COHORT_KEY = "us_etf_exact20_monthly"


def test_actual_compile_and_submit_paths_wire_exact20_fail_closed_guard() -> None:
    execution_source = Path("src/style_rotation/runtime/execution_context.py").read_text(
        encoding="utf-8"
    )
    submit_source = Path("src/style_rotation/runtime/suite_runtime_commands.py").read_text(
        encoding="utf-8"
    )
    assert "validate_exact20_runtime_binding(" in execution_source
    assert "registry.catalog_version<>'0.23.4'" in submit_source
    assert "OR context.asset_context_class<>'etf'" in submit_source
    assert "risk_dataset.dataset_key='us_etf_daily_market_exact20'" in submit_source
    assert "cohort.cohort_key=CASE graph.frequency" in submit_source


@pytest.mark.parametrize(
    ("asset_class", "dataset", "frequency", "cohort"),
    [
        ("large_cap", DATASET_KEY, "weekly", WEEKLY_COHORT_KEY),
        ("etf", "us_equity_daily_market_canonical", "weekly", WEEKLY_COHORT_KEY),
        ("etf", DATASET_KEY, "weekly", "sp500_weekly_evaluation_cohort"),
        ("etf", DATASET_KEY, "monthly", WEEKLY_COHORT_KEY),
    ],
)
def test_actual_exact20_runtime_guard_rejects_wrong_domain_bindings(
    asset_class: str, dataset: str, frequency: str, cohort: str
) -> None:
    with pytest.raises(ValueError):
        validate_exact20_runtime_binding(
            registry_catalog_version="0.23.4",
            asset_context_class=asset_class,
            dataset_key=dataset,
            frequency=frequency,
            cohort_key=cohort,
        )


def test_stock_dataset_is_not_misclassified_by_mixed_registry_release() -> None:
    validate_exact20_runtime_binding(
        registry_catalog_version="0.23.4",
        asset_context_class="large_cap",
        dataset_key="us_sp500_historical_daily_free_research",
        frequency="monthly",
        cohort_key="sp500_monthly_evaluation_cohort",
    )


def test_execution_context_accepts_inherited_overlay_coverage() -> None:
    execution_source = Path("src/style_rotation/runtime/execution_context.py").read_text(
        encoding="utf-8"
    )
    assert "WITH resolved_coverage AS" in execution_source
    assert "binding.overlay_dataset_publication_id" in execution_source
    assert "binding.base_dataset_publication_id" in execution_source
