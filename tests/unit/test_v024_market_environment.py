from __future__ import annotations

import pytest

from style_rotation.data.asset_pool import AssetRuntimeScope
from style_rotation.experiment.market_environment import (
    MarketExecutionEnvironmentError,
    load_market_execution_adapter,
    require_market_execution_environment,
    resolve_market_execution_environment,
)


@pytest.mark.parametrize(
    ("universe_key", "instrument_family", "environment_key"),
    [
        ("us_etf_exact20_research", "etf", "us_etf_v1"),
        ("sp500_historical_free_research", "stock", "us_sp500_stock_v1"),
        ("sp500_current_production", "stock", "us_sp500_stock_v1"),
    ],
)
def test_us_assets_resolve_their_instrument_specific_active_environment(
    universe_key: str,
    instrument_family: str,
    environment_key: str,
) -> None:
    scope = AssetRuntimeScope(
        universe_key=universe_key,
        market_keys=("US",),
        instrument_families=(instrument_family,),
        currencies=("USD",),
        calendar_keys=("XNYS",),
    )

    environment = resolve_market_execution_environment(scope)

    assert environment.environment_key == environment_key
    assert environment.market_key == "US"


def test_cn_etf_identity_resolves_the_active_cn_execution_environment() -> None:
    scope = AssetRuntimeScope(
        universe_key="cn_domestic_equity_etf_research",
        market_keys=("CN",),
        instrument_families=("etf",),
        currencies=("CNY",),
        calendar_keys=("XSHE", "XSHG"),
    )

    environment = resolve_market_execution_environment(scope)
    adapter = load_market_execution_adapter(environment)

    assert environment.environment_key == "cn_domestic_equity_etf_v1"
    assert environment.benchmark_subject_security_key == "cn:xshg:510300"
    assert adapter.security_sell_delay_sessions == 1
    assert adapter.can_enter(base_tradable=True, reason_codes=())
    assert not adapter.can_enter(
        base_tradable=True,
        reason_codes=("cn_price_limit_up_at_open",),
    )
    assert not adapter.can_exit(
        base_tradable=True,
        reason_codes=("cn_price_limit_down_at_open",),
    )


@pytest.mark.parametrize(
    "universe_key",
    ["cn_etf_style9_plus_star1", "cn_etf_industry6"],
)
def test_cn_etf_environment_is_not_coupled_to_one_descriptive_pool(
    universe_key: str,
) -> None:
    scope = AssetRuntimeScope(
        universe_key=universe_key,
        market_keys=("CN",),
        instrument_families=("etf",),
        currencies=("CNY",),
        calendar_keys=("XSHE", "XSHG"),
    )

    assert resolve_market_execution_environment(scope).environment_key == (
        "cn_domestic_equity_etf_v1"
    )


def test_run_context_cannot_substitute_an_environment_key() -> None:
    scope = AssetRuntimeScope(
        universe_key="us_etf_exact20_research",
        market_keys=("US",),
        instrument_families=("etf",),
        currencies=("USD",),
        calendar_keys=("XNYS",),
    )

    with pytest.raises(
        MarketExecutionEnvironmentError,
        match="market_execution_environment_differs_from_resolved_asset_scope",
    ):
        require_market_execution_environment("cn_domestic_equity_etf_v1", scope)


def test_us_stock_environment_is_not_coupled_to_one_descriptive_pool() -> None:
    scope = AssetRuntimeScope(
        universe_key="arbitrary_us_stock_pool",
        market_keys=("US",),
        instrument_families=("stock",),
        currencies=("USD",),
        calendar_keys=("XNYS",),
    )

    assert resolve_market_execution_environment(scope).environment_key == (
        "us_sp500_stock_v1"
    )


def test_mixed_instrument_families_cannot_resolve_an_environment() -> None:
    scope = AssetRuntimeScope(
        universe_key="sp500_historical_free_research",
        market_keys=("US",),
        instrument_families=("etf", "stock"),
        currencies=("USD",),
        calendar_keys=("XNYS",),
    )

    with pytest.raises(
        MarketExecutionEnvironmentError,
        match=(
            "market_execution_environment_requires_one_market_"
            "instrument_family_and_currency"
        ),
    ):
        resolve_market_execution_environment(scope)
