from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from style_rotation.v023.contracts import ExpressionNode
from style_rotation.v023.expression_runtime import ExpressionRuntime
from style_rotation.v023.factor_library_catalog import build_factor_library_manifest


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
        op="ThresholdState",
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
