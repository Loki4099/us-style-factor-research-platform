from __future__ import annotations

from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from style_rotation.factor.expression_runtime import ExpressionRuntime
from style_rotation.factor.library_catalog import build_factor_library_manifest
from style_rotation.factor.library_contracts import ExpressionNode
from style_rotation.runtime import processing_runtime as legacy_runtime


def _inputs() -> dict[str, pd.Series]:
    sessions = pd.date_range("2026-01-02", periods=10, freq="B")
    index = pd.MultiIndex.from_product(
        [["A", "B"], sessions], names=["asset_id", "session_date"]
    )
    close = pd.Series(
        [*(100.0 + np.arange(10)), *(200.0 + 2.0 * np.arange(10))],
        index=index,
    )
    return {
        "close_adj": close,
        "open_adj": close - 1.0,
        "high_adj": close + 2.0,
        "low_adj": close - 3.0,
        "volume_qlib_adjusted": pd.Series(
            [*(1000.0 + 10.0 * np.arange(10)), *(2000.0 + 20.0 * np.arange(10))],
            index=index,
        ),
    }


def _qlib(*names: str):
    wanted = set(names)
    return tuple(
        item
        for item in build_factor_library_manifest().definitions
        if item.namespace == "qlib_alpha158_no_vwap_v0_9_7"
        and item.display_name in wanted
    )


def test_qlib_vertical_slice_executes_selected_outputs_only() -> None:
    definitions = _qlib("KMID", "ROC5", "BETA5", "RSQR5", "RESI5")
    result = ExpressionRuntime(_inputs()).evaluate_definitions(definitions)
    final = ("A", pd.Timestamp("2026-01-15"))

    assert result.stats.requested_outputs == 5
    assert set(result.outputs) == {item.definition_id for item in definitions}
    assert result.outputs["qlib.v0_9_7.KMID"].loc[final] == pytest.approx(1.0 / 108.0)
    assert result.outputs["qlib.v0_9_7.ROC5"].loc[final] == pytest.approx(104.0 / 109.0)
    assert result.outputs["qlib.v0_9_7.BETA5"].loc[final] == pytest.approx(1.0 / 109.0)
    assert result.outputs["qlib.v0_9_7.RSQR5"].loc[final] == pytest.approx(1.0)
    assert result.outputs["qlib.v0_9_7.RESI5"].loc[final] == pytest.approx(0.0, abs=1e-14)
    assert result.stats.cache_hits > 0


def test_selected_probe_nodes_share_the_terminal_expression_cache() -> None:
    definition = _qlib("ROC5")[0]
    result = ExpressionRuntime(_inputs()).evaluate_definitions(
        (definition,),
        selected_probe_nodes={"semantic-node-roc5": definition.raw_expression},
    )

    assert result.stats.requested_outputs == 1
    assert result.stats.requested_probe_outputs == 1
    assert result.stats.cache_hits >= 1
    pd.testing.assert_series_equal(
        result.outputs[definition.definition_id],
        result.probe_outputs["semantic-node-roc5"],
    )


def test_scalar_probe_is_rejected_without_changing_terminal_semantics() -> None:
    definition = _qlib("ROC5")[0]
    scalar = ExpressionNode(
        op="Constant",
        params={"value": 1.0},
        args=(),
        dtype="float64",
        axis="scalar",
        unit="dimensionless",
    )

    with pytest.raises(ValueError, match="probe expression is scalar"):
        ExpressionRuntime(_inputs()).evaluate_definitions(
            (definition,), selected_probe_nodes={"semantic-constant": scalar}
        )


def test_qlib_partial_window_and_constant_regression_semantics() -> None:
    inputs = _inputs()
    inputs["close_adj"] = pd.Series(100.0, index=inputs["close_adj"].index)
    outputs = ExpressionRuntime(inputs).evaluate_definitions(
        _qlib("MA5", "STD5", "BETA5", "RSQR5", "RESI5")
    ).outputs
    first = ("A", pd.Timestamp("2026-01-02"))
    second = ("A", pd.Timestamp("2026-01-05"))

    assert outputs["qlib.v0_9_7.MA5"].loc[first] == 1.0
    assert np.isnan(outputs["qlib.v0_9_7.STD5"].loc[first])
    assert outputs["qlib.v0_9_7.BETA5"].loc[second] == pytest.approx(0.0)
    assert np.isnan(outputs["qlib.v0_9_7.RSQR5"].loc[second])
    assert outputs["qlib.v0_9_7.RESI5"].loc[second] == pytest.approx(0.0)


def test_vectorized_qlib_regression_matches_independent_window_reference() -> None:
    sessions = pd.date_range("2026-01-02", periods=17, freq="B")
    index = pd.MultiIndex.from_product(
        [["A"], sessions], names=["asset_id", "session_date"]
    )
    close = pd.Series(
        [
            10.0,
            11.5,
            np.nan,
            12.0,
            15.0,
            14.0,
            18.5,
            np.nan,
            17.0,
            21.0,
            20.5,
            24.0,
            26.0,
            25.0,
            29.0,
            31.0,
            30.0,
        ],
        index=index,
    )
    inputs = _inputs()
    for key in inputs:
        inputs[key] = close
    outputs = ExpressionRuntime(inputs).evaluate_definitions(
        _qlib("BETA5", "RSQR5", "RESI5")
    ).outputs

    slope, rsquare, residual = _slow_qlib_regression(close.droplevel(0), window=5)
    expected = {
        "qlib.v0_9_7.BETA5": slope / close.droplevel(0),
        "qlib.v0_9_7.RSQR5": rsquare,
        "qlib.v0_9_7.RESI5": residual / close.droplevel(0),
    }
    for definition_id, expected_values in expected.items():
        actual = outputs[definition_id].droplevel(0)
        np.testing.assert_allclose(
            actual.to_numpy(), expected_values.to_numpy(), rtol=1e-12, atol=1e-12
        )


def _slow_qlib_regression(
    series: pd.Series, *, window: int
) -> tuple[pd.Series, pd.Series, pd.Series]:
    slopes = pd.Series(np.nan, index=series.index, dtype="float64")
    rsquares = slopes.copy()
    residuals = slopes.copy()
    values = series.to_numpy(dtype="float64")
    for end in range(len(values)):
        start = max(0, end - window + 1)
        local_y = values[start : end + 1]
        local_x = np.arange(start + 1, end + 2, dtype="float64")
        valid = np.isfinite(local_y)
        if valid.sum() < 2:
            continue
        x = local_x[valid]
        y = local_y[valid]
        centered_x = x - x.mean()
        centered_y = y - y.mean()
        x_sum_square = float(np.dot(centered_x, centered_x))
        cross_product = float(np.dot(centered_x, centered_y))
        slope = cross_product / x_sum_square
        intercept = y.mean() - slope * x.mean()
        slopes.iloc[end] = slope
        if np.isfinite(values[end]):
            residuals.iloc[end] = values[end] - (slope * (end + 1) + intercept)
        if not np.isclose(y.std(ddof=1), 0, atol=2e-5):
            y_sum_square = float(np.dot(centered_y, centered_y))
            rsquares.iloc[end] = cross_product**2 / (x_sum_square * y_sum_square)
    return slopes, rsquares, residuals


def test_stage3_cross_sectional_rank_preserves_ties_and_missing() -> None:
    session = pd.Timestamp("2026-01-02")
    index = pd.MultiIndex.from_tuples(
        [("A", session), ("B", session), ("C", session), ("D", session)],
        names=["asset_id", "session_date"],
    )
    values = pd.Series([1.0, 2.0, 2.0, np.nan], index=index)
    field = ExpressionNode(
        op="Field",
        params={"field_key": "factor"},
        dtype="float64",
        axis="asset_panel",
        unit="dimensionless",
    )
    rank = ExpressionNode(
        op="CSRank",
        args=(field,),
        params={"direction": 1},
        dtype="float64",
        axis="asset_panel",
        unit="dimensionless",
    )

    result = ExpressionRuntime({"factor": values}).evaluate(rank)
    assert isinstance(result, pd.Series)
    assert result.loc[("A", session)] == -1.0
    assert result.loc[("B", session)] == 0.5
    assert result.loc[("C", session)] == 0.5
    assert np.isnan(result.loc[("D", session)])


def test_stage3_threshold_and_cross_event_are_parameterized_and_missing_safe() -> None:
    sessions = pd.date_range("2026-01-02", periods=5, freq="B")
    index = pd.MultiIndex.from_product(
        [["A"], sessions], names=["asset_id", "session_date"]
    )
    values = pd.Series([-1.0, 0.5, 1.5, np.nan, -0.5], index=index)
    field = ExpressionNode(
        op="Field",
        params={"field_key": "factor"},
        dtype="float64",
        axis="asset_panel",
        unit="dimensionless",
    )
    threshold = ExpressionNode(
        op="ThresholdState",
        args=(field,),
        params={"operator": "gt", "threshold": 0.0, "true_score": 1.0, "false_score": -1.0},
        dtype="float64",
        axis="asset_panel",
        unit="dimensionless",
    )
    cross = ExpressionNode(
        op="CrossEvent",
        args=(field,),
        params={
            "previous_operator": "lte",
            "previous_threshold": 0.0,
            "current_operator": "gt",
            "current_threshold": 0.0,
            "event_score": 2.0,
            "otherwise_score": 0.0,
        },
        dtype="event",
        axis="asset_panel",
        unit="event_score",
    )
    runtime = ExpressionRuntime({"factor": values})

    threshold_values = runtime.evaluate(threshold)
    cross_values = runtime.evaluate(cross)

    assert isinstance(threshold_values, pd.Series)
    assert isinstance(cross_values, pd.Series)
    np.testing.assert_allclose(
        threshold_values.to_numpy(), [-1.0, 1.0, 1.0, np.nan, -1.0]
    )
    np.testing.assert_allclose(cross_values.to_numpy(), [np.nan, 2.0, 0.0, np.nan, np.nan])


def test_all_core_factor_expressions_execute_with_complete_history() -> None:
    sessions = pd.date_range("2024-01-02", periods=320, freq="B")
    index = pd.MultiIndex.from_product(
        [["A", "B"], sessions], names=["asset_id", "session_date"]
    )
    trend = np.arange(320, dtype="float64")
    close_a = 100.0 + trend * 0.15 + np.sin(trend / 5.0) * 3.0
    close_b = 80.0 + trend * 0.11 + np.cos(trend / 7.0) * 2.0
    close = pd.Series(np.concatenate([close_a, close_b]), index=index)
    volume = pd.Series(
        np.concatenate([1_000_000.0 + trend * 1000, 800_000.0 + trend * 700]),
        index=index,
    )
    inputs = {
        "close_adj": close,
        "close_raw": close,
        "volume_provider_split_normalized": volume,
    }
    definitions = tuple(
        item
        for item in build_factor_library_manifest().definitions
        if item.namespace == "core"
    )

    result = ExpressionRuntime(inputs).evaluate_definitions(definitions)

    assert len(result.outputs) == 28
    final = ("A", sessions[-1])
    assert all(np.isfinite(values.loc[final]) for values in result.outputs.values())
    assert result.outputs["core.rsi.w14"].loc[final] >= 0.0
    assert result.outputs["core.rsi.w14"].loc[final] <= 100.0
    assert result.outputs["core.maximum_drawdown.w60"].loc[final] >= 0.0


def test_all_core_factors_match_the_v022_migration_oracle_row_for_row() -> None:
    sessions = pd.date_range("2024-01-02", periods=320, freq="B")
    index = pd.MultiIndex.from_product(
        [["A", "B"], sessions], names=["asset_id", "session_date"]
    )
    time = np.arange(320, dtype="float64")
    close = pd.Series(
        np.concatenate(
            [
                100.0 + time * 0.12 + np.sin(time / 5.0) * 2.0,
                80.0 + time * 0.09 + np.cos(time / 7.0) * 1.5,
            ]
        ),
        index=index,
    )
    volume = pd.Series(
        np.concatenate([1_000_000.0 + time * 500, 700_000.0 + time * 350]),
        index=index,
    )
    definitions = tuple(
        item
        for item in build_factor_library_manifest().definitions
        if item.namespace == "core"
    )
    actual = ExpressionRuntime(
        {
            "close_adj": close,
            "close_raw": close,
            "volume_provider_split_normalized": volume,
        }
    ).evaluate_definitions(definitions).outputs
    legacy_close = {
        (asset, session.date()): Decimal(str(value))
        for (asset, session), value in close.items()
    }
    legacy_volume = {
        (asset, session.date()): Decimal(str(value))
        for (asset, session), value in volume.items()
    }
    _, _, daily_impact = legacy_runtime.amihud_daily_primitives(
        legacy_close, legacy_close, legacy_volume
    )

    def window(name: str) -> int:
        return int(name.rsplit("w", 1)[1])

    for definition in definitions:
        name = definition.display_name
        if name.startswith("total_return"):
            expected = legacy_runtime.total_return(legacy_close, window=window(name))
        elif name.startswith("lagged_return"):
            expected = legacy_runtime.lagged_return(
                legacy_close,
                long_window=int(name.split(".l", 1)[1].split("_", 1)[0]),
                skip_window=int(name.rsplit("s", 1)[1]),
            )
        elif name.startswith("moving_average_ratio"):
            expected = legacy_runtime.moving_average_ratio(
                legacy_close,
                short_window=int(name.split(".s", 1)[1].split("_", 1)[0]),
                long_window=int(name.rsplit("l", 1)[1]),
            )
        elif name.startswith("rsi"):
            expected = legacy_runtime.rsi_wilder(legacy_close, window=window(name))
        elif name.startswith("return_skewness"):
            expected = legacy_runtime.return_skewness(legacy_close, window=window(name))
        elif name.startswith("return_excess_kurtosis"):
            expected = legacy_runtime.return_excess_kurtosis(
                legacy_close, window=window(name)
            )
        elif name.startswith("realized_volatility"):
            expected = legacy_runtime.realized_volatility(legacy_close, window=window(name))
        elif name.startswith("downside_deviation"):
            expected = legacy_runtime.downside_deviation(legacy_close, window=window(name))
        elif name.startswith("maximum_drawdown"):
            expected = legacy_runtime.maximum_drawdown(legacy_close, window=window(name))
        elif name.startswith("relative_dollar_volume"):
            expected = legacy_runtime.relative_dollar_volume(
                legacy_close, legacy_volume, window=window(name)
            )
        elif name.startswith("amihud_illiquidity"):
            expected = legacy_runtime.rolling_mean(daily_impact, window=window(name))
        elif name.startswith("ppo_histogram"):
            expected = legacy_runtime.ppo_histogram(
                legacy_close, fast_window=12, slow_window=26, signal_window=9
            )
        else:
            raise AssertionError(f"unmapped core migration oracle: {name}")
        expected_values = np.array(
            [
                (
                    np.nan
                    if expected[(asset, session.date())] is None
                    else float(expected[(asset, session.date())])
                )
                for asset, session in index
            ]
        )
        np.testing.assert_allclose(
            actual[definition.definition_id].to_numpy(),
            expected_values,
            rtol=1e-9,
            atol=1e-9,
            err_msg=name,
        )


def test_reference_join_and_fp_beta_match_original_research_formula() -> None:
    sessions = pd.date_range("2024-01-02", periods=40, freq="B")
    panel_index = pd.MultiIndex.from_product(
        [["A", "B"], sessions], names=["asset_id", "session_date"]
    )
    reference_index = pd.MultiIndex.from_product(
        [["SPY"], sessions], names=["asset_id", "session_date"]
    )
    market_close = pd.Series(
        100.0 * np.exp(np.arange(40) * 0.001 + np.sin(np.arange(40) / 3) * 0.01),
        index=reference_index,
    )
    panel_close = pd.Series(
        np.concatenate(
            [
                50.0 * np.exp(np.arange(40) * 0.0015 + np.sin(np.arange(40) / 4) * 0.02),
                80.0 * np.exp(np.arange(40) * 0.0005 + np.cos(np.arange(40) / 5) * 0.015),
            ]
        ),
        index=panel_index,
    )
    stock = ExpressionNode(
        op="Field",
        params={"field_key": "close_adj"},
        dtype="float64",
        axis="asset_panel",
        unit="price",
    )
    reference = ExpressionNode(
        op="ReferenceAssetJoin",
        args=(
            ExpressionNode(
                op="Field",
                params={"field_key": "SPY.close_adj"},
                dtype="float64",
                axis="reference_series",
                unit="price",
            ),
        ),
        params={"reference": "SPY"},
        dtype="float64",
        axis="asset_panel",
        unit="price",
    )

    def log_return(node: ExpressionNode, sessions: int) -> ExpressionNode:
        return ExpressionNode(
            op="LogReturn",
            args=(node,),
            params={"sessions": sessions},
            dtype="float64",
            axis="asset_panel",
            unit="log_return",
        )

    beta = ExpressionNode(
        op="RollingMultivariateOLS",
        args=(
            log_return(stock, 3),
            log_return(reference, 3),
            log_return(stock, 1),
            log_return(reference, 1),
        ),
        params={
            "correlation_window": 20,
            "volatility_window": 10,
            "min_periods": 15,
            "method": "frazzini_pedersen_beta",
        },
        dtype="float64",
        axis="asset_panel",
        unit="dimensionless",
    )
    actual = ExpressionRuntime(
        {"close_adj": panel_close, "SPY.close_adj": market_close}
    ).evaluate(beta)
    assert isinstance(actual, pd.Series)

    market = market_close.droplevel(0)
    expected_market_three = np.log(market).diff(3)
    expected_market_daily = np.log(market).diff()
    for asset in ("A", "B"):
        prices = panel_close.xs(asset)
        stock_three = np.log(prices).diff(3)
        stock_daily = np.log(prices).diff()
        expected = (
            stock_three.rolling(20, min_periods=15).corr(expected_market_three)
            * stock_daily.rolling(10, min_periods=10).std(ddof=1)
            / expected_market_daily.rolling(10, min_periods=10).std(ddof=1)
        )
        np.testing.assert_allclose(
            actual.xs(asset).to_numpy(), expected.to_numpy(), rtol=1e-12, atol=1e-12
        )


def test_all_market_context_expressions_execute_without_asset_broadcast() -> None:
    sessions = pd.date_range("2023-01-03", periods=320, freq="B")
    reference_index = pd.MultiIndex.from_product(
        [["REF"], sessions], names=["asset_id", "session_date"]
    )
    assets = tuple(f"A{value:03d}" for value in range(205))
    panel_index = pd.MultiIndex.from_product(
        [assets, sessions], names=["asset_id", "session_date"]
    )
    time = np.arange(320, dtype="float64")

    def reference(values: np.ndarray) -> pd.Series:
        return pd.Series(values, index=reference_index)

    panel_return_matrix = np.column_stack(
        [
            np.sin(time / 7.0) * 0.006
            + np.cos(time / (9.0 + asset_number % 13)) * 0.004
            + asset_number * 1e-7
            for asset_number in range(len(assets))
        ]
    )
    panel_close_matrix = 50.0 * np.exp(np.cumsum(panel_return_matrix, axis=0))
    panel_close = pd.Series(panel_close_matrix.T.reshape(-1), index=panel_index)
    panel_returns = pd.Series(panel_return_matrix.T.reshape(-1), index=panel_index)
    fred_10 = np.where(time % 4 == 0, 4.0 + time / 10000, np.nan)
    fred_3m = np.where(time % 4 == 0, 3.0 + time / 12000, np.nan)
    fred_2 = np.where(time % 4 == 0, 3.5 + time / 11000, np.nan)
    inputs = {
        "close_adj": panel_close,
        "SPY.close_adj": reference(100.0 * np.exp(time * 0.0005 + np.sin(time / 8) * 0.02)),
        "RSP.close_adj": reference(90.0 * np.exp(time * 0.0006 + np.cos(time / 10) * 0.02)),
        "VIX.close_raw": reference(18.0 + np.sin(time / 6) * 3.0),
        "SPY.close_raw": reference(100.0 + time * 0.1),
        "SPY.volume_provider_split_normalized": reference(1_000_000.0 + time * 1000),
        "FRED.DGS10": reference(fred_10),
        "FRED.DGS3MO": reference(fred_3m),
        "FRED.DGS2": reference(fred_2),
        "eligible_universe.close_adj": panel_close,
        "eligible_universe.log_return_1d": panel_returns,
    }
    definitions = tuple(
        item
        for item in build_factor_library_manifest().definitions
        if item.namespace == "context"
    )

    result = ExpressionRuntime(inputs).evaluate_definitions(definitions)

    assert len(result.outputs) == 20
    assert all(len(values) == 320 for values in result.outputs.values())
    assert all(np.isfinite(values.iloc[-1]) for values in result.outputs.values())
    assert all(
        set(values.index.get_level_values(0)) == {"REF"}
        or set(values.index.get_level_values(0)) == {"__context__"}
        for values in result.outputs.values()
    )
    expected_log_rv = np.log(
        np.sqrt(252.0) * result.outputs["context.SPY_LOG_RV_21"]
    )
    np.testing.assert_allclose(
        result.outputs["context.MKT_LOG_RV21"].dropna().to_numpy(),
        expected_log_rv.dropna().to_numpy(),
        rtol=0.0,
        atol=1e-12,
    )


def test_all_xs_factor_expressions_execute_on_shared_panel() -> None:
    sessions = pd.date_range("2018-01-02", periods=1320, freq="B")
    panel_index = pd.MultiIndex.from_product(
        [["A", "B"], sessions], names=["asset_id", "session_date"]
    )
    reference_index = pd.MultiIndex.from_product(
        [["SPY"], sessions], names=["asset_id", "session_date"]
    )
    time = np.arange(1320, dtype="float64")
    close_a = 50.0 * np.exp(time * 0.0004 + np.sin(time / 17) * 0.03)
    close_b = 70.0 * np.exp(time * 0.0003 + np.cos(time / 19) * 0.025)
    close = pd.Series(np.concatenate([close_a, close_b]), index=panel_index)
    volume = pd.Series(
        np.concatenate([1_000_000.0 + time * 200, 800_000.0 + time * 150]),
        index=panel_index,
    )
    market = pd.Series(
        100.0 * np.exp(time * 0.00035 + np.sin(time / 23) * 0.02),
        index=reference_index,
    )
    definitions = tuple(
        item
        for item in build_factor_library_manifest().definitions
        if item.namespace == "xs"
    )

    result = ExpressionRuntime(
        {
            "close_adj": close,
            "close_split_adjusted": close,
            "close_raw": close,
            "volume_provider_split_normalized": volume,
            "SPY.close_adj": market,
        }
    ).evaluate_definitions(definitions)

    assert len(result.outputs) == 11
    final = ("A", sessions[-1])
    assert all(np.isfinite(values.loc[final]) for values in result.outputs.values())


def test_xs_rich_fixture_matches_frozen_momentum_reversion_oracle() -> None:
    sessions = pd.bdate_range("2014-01-02", periods=1400)
    time = np.arange(len(sessions), dtype="float64")
    market_return = 0.00025 + 0.0045 * np.sin(time / 11.0) + 0.0025 * np.cos(time / 7.0)
    stock_returns = {
        "A": 0.55 * market_return + 0.0025 * np.sin(time / 3.7),
        "B": 1.45 * market_return + 0.0030 * np.cos(time / 5.3),
        "C": 0.90 * market_return
        + 0.0020 * np.sin(time / 8.2)
        + 0.0010 * np.cos(time / 4.1),
    }
    closes = {
        asset: 50.0 * np.exp(np.cumsum(values))
        for asset, values in stock_returns.items()
    }
    panel_index = pd.MultiIndex.from_product(
        [tuple(closes), sessions], names=["asset_id", "session_date"]
    )
    close = pd.Series(np.concatenate(tuple(closes.values())), index=panel_index)
    volume = pd.Series(
        np.concatenate(
            tuple(1_000_000.0 + 10_000.0 * np.sin(time / (7.0 + i)) for i in range(3))
        ),
        index=panel_index,
    )
    reference_index = pd.MultiIndex.from_product(
        [["SPY"], sessions], names=panel_index.names
    )
    market = pd.Series(
        100.0 * np.exp(np.cumsum(market_return)), index=reference_index
    )
    definitions = tuple(
        item
        for item in build_factor_library_manifest().definitions
        if item.namespace == "xs"
    )
    outputs = ExpressionRuntime(
        {
            "close_adj": close,
            "close_split_adjusted": close,
            "close_raw": close,
            "volume_provider_split_normalized": volume,
            "SPY.close_adj": market,
        }
    ).evaluate_definitions(definitions).outputs
    signal = pd.Timestamp("2019-05-15")
    expected = {
        "XS001_MOM_255_0": (-0.002310620174172, -0.010501250643743, -0.003854567827745),
        "XS002_MOM_12_1": (-0.015839877140124, -0.027503451411110, -0.022539359470747),
        "XS003_MOM_12_7": (0.004450572487606, 0.044504932769028, 0.023794519290548),
        "XS004_HIGH_52W": (0.966741072678036, 0.926934396784856, 0.963893049575555),
        "XS007_ST_REV_21": (0.005994518939335, 0.023504865672788, 0.014948458646634),
        "XS008_SAME_MONTH_5Y": (0.012149527079558, -0.008976495970768, 0.017986168302884),
        "XS013_LOW_BETA_FP": (0.553802825465227, 1.453307050901431, 0.876812811836274),
        "XS015_MAX_21": (0.005362456237653, 0.011231376819579, 0.006388440823812),
        "XS018_AMIHUD_252": (
            3.4035657977638135e-11,
            5.6193702813759155e-11,
            4.139719245170482e-11,
        ),
        "XS019_PRICE_DELAY_52W": (0.009749999491191, 0.003664948612931, 0.014948198507829),
        "XS020_VOLUME_SHOCK_50D": (0.24, 0.18, 0.02),
    }
    for definition in definitions:
        actual = [
            outputs[definition.definition_id].loc[(asset, signal)]
            for asset in ("A", "B", "C")
        ]
        np.testing.assert_allclose(
            actual, expected[definition.display_name], rtol=1e-12, atol=1e-15
        )


def test_runtime_fails_closed_for_missing_field_and_unimplemented_operator() -> None:
    field = ExpressionNode(
        op="Field",
        params={"field_key": "missing"},
        dtype="float64",
        axis="asset_panel",
        unit="price",
    )
    with pytest.raises(ValueError, match="missing required field"):
        ExpressionRuntime(_inputs()).evaluate(field)

    unsupported = ExpressionNode(
        op="UnimplementedOperator",
        args=(
            ExpressionNode(
                op="Field",
                params={"field_key": "close_adj"},
                dtype="float64",
                axis="asset_panel",
                unit="price",
            ),
        ),
        params={"operator": "gt", "threshold": 0.0},
        dtype="float64",
        axis="asset_panel",
        unit="dimensionless",
    )
    with pytest.raises(ValueError, match="no runtime implementation"):
        ExpressionRuntime(_inputs()).evaluate(unsupported)
