from __future__ import annotations

import ast
from pathlib import Path

import pytest

from style_rotation.data.consumer.runtime_guard import validate_exact20_runtime_binding
from style_rotation.v023.etf_exact20_environment import (
    DATASET_KEY,
    MONTHLY_COHORT_KEY,
    REGISTRY_CATALOG_VERSION,
    REGISTRY_VERSION_NUMBER,
    WEEKLY_COHORT_KEY,
    relational_provider_volume,
    validate_etf_compile_context,
)


def test_exact20_etf_compile_context_accepts_only_frozen_bindings() -> None:
    validate_etf_compile_context(
        asset_context_class="etf",
        dataset_key=DATASET_KEY,
        cohort_key=WEEKLY_COHORT_KEY,
    )
    validate_etf_compile_context(
        asset_context_class="etf",
        dataset_key=DATASET_KEY,
        cohort_key=MONTHLY_COHORT_KEY,
    )


@pytest.mark.parametrize(
    ("asset_context_class", "dataset_key", "cohort_key"),
    [
        ("large_cap", DATASET_KEY, WEEKLY_COHORT_KEY),
        ("etf", "us_equity_daily_market_canonical", WEEKLY_COHORT_KEY),
        ("etf", DATASET_KEY, "sp500_weekly_evaluation_cohort"),
    ],
)
def test_exact20_etf_compile_context_fails_closed(
    asset_context_class: str, dataset_key: str, cohort_key: str
) -> None:
    with pytest.raises(ValueError):
        validate_etf_compile_context(
            asset_context_class=asset_context_class,
            dataset_key=dataset_key,
            cohort_key=cohort_key,
        )


def test_exact20_publisher_has_no_old_v7_alias_or_dynamic_member_floor() -> None:
    path = Path("src/style_rotation/v023/etf_exact20_environment.py")
    source = path.read_text(encoding="utf-8")
    ast.parse(source)
    assert "us_etf_daily_market_frozen_v6_baseline" not in source
    assert "0.22.4" not in source
    assert "len(new_symbols)" not in source
    assert "sp500_weekly" not in source.casefold()
    assert "sp500_monthly" not in source.casefold()
    assert REGISTRY_VERSION_NUMBER == 23006
    assert REGISTRY_CATALOG_VERSION == "0.23.4"
    assert "release.catalog_version='0.22.3'" in source


def test_exact20_semantic_documents_do_not_include_audit_actor() -> None:
    source = Path("src/style_rotation/v023/etf_exact20_environment.py").read_text(encoding="utf-8")
    ast.parse(source)
    # The sole occurrence is the Quality INSERT bind parameter, not a semantic
    # document member; generic services likewise keep their audit column separate.
    assert source.count('"created_by": created_by') == 1
    assert source.count("deterministic_artifact_id=True") >= 10
    assert "published_at=datetime(2026, 8, 24" in source


def test_actual_compile_and_submit_paths_wire_exact20_fail_closed_guard() -> None:
    execution_source = Path("src/style_rotation/v022/execution_context.py").read_text(
        encoding="utf-8"
    )
    submit_source = Path("src/style_rotation/v022/suite_runtime_commands.py").read_text(
        encoding="utf-8"
    )
    assert "validate_exact20_runtime_binding(" in execution_source
    assert "registry.catalog_version<>'0.23.4'" in submit_source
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


def test_relational_volume_never_truncates_fractional_implied_raw_volume() -> None:
    row = {
        "raw_as_traded_ohlcv": {"volume": "3996.75"},
        "split_adjusted_ohlcv": {"volume": "4920"},
    }
    assert relational_provider_volume(row) == 4920
    row["split_adjusted_ohlcv"]["volume"] = "4920.5"
    with pytest.raises(ValueError):
        relational_provider_volume(row)
