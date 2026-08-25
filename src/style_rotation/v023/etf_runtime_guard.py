from __future__ import annotations


def validate_exact20_runtime_binding(
    *,
    registry_catalog_version: str,
    asset_context_class: str,
    dataset_key: str,
    frequency: str | None = None,
    cohort_key: str | None = None,
) -> None:
    """Fail closed for the frozen 0.23.4 ETF execution environment."""

    if registry_catalog_version != "0.23.4":
        return
    if asset_context_class != "etf":
        raise ValueError("exact20_runtime_requires_etf_asset_context")
    if dataset_key != "us_etf_daily_market_exact20":
        raise ValueError("exact20_runtime_forbids_stock_dataset_fallback")
    if frequency is None and cohort_key is None:
        return
    expected = {
        "weekly": "us_etf_exact20_weekly",
        "monthly": "us_etf_exact20_monthly",
    }.get(frequency or "")
    if expected is None or cohort_key != expected:
        raise ValueError("exact20_runtime_forbids_stock_cohort_fallback")
