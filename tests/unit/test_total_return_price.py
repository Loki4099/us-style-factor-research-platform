from __future__ import annotations

import numpy as np
import pytest

from style_rotation.data.total_return import calculate_total_return_ohlc


def _calculate(
    close: list[float],
    *,
    dividend: list[float] | None = None,
    capital_gain: list[float] | None = None,
):
    count = len(close)
    return calculate_total_return_ohlc(
        open_price=close,
        high_price=[value + 1 for value in close],
        low_price=[value - 1 for value in close],
        close_price=close,
        cash_dividend=dividend or [0.0] * count,
        capital_gain_distribution=capital_gain or [0.0] * count,
    )


def test_cash_and_capital_gain_enter_the_effective_session_return() -> None:
    result = _calculate(
        [100.0, 98.0, 97.0],
        dividend=[0.0, 2.0, 0.0],
        capital_gain=[0.0, 0.0, 1.0],
    )

    np.testing.assert_allclose(result.total_return_index, [1.0, 1.0, 1.0])
    np.testing.assert_allclose(result.close_adjusted, result.total_return_index)
    assert np.isnan(result.period_return[0])
    np.testing.assert_allclose(result.period_return[1:], [0.0, 0.0])


def test_append_does_not_rescale_existing_total_return_prices() -> None:
    prefix = _calculate([100.0, 102.0], dividend=[0.0, 2.0])
    extended = _calculate([100.0, 102.0, 99.0], dividend=[0.0, 2.0, 3.0])

    np.testing.assert_allclose(
        extended.total_return_index[:2], prefix.total_return_index, rtol=0.0, atol=0.0
    )
    np.testing.assert_allclose(
        extended.open_adjusted[:2], prefix.open_adjusted, rtol=0.0, atol=0.0
    )


def test_distribution_on_coordinate_base_fails_closed_without_prior_close() -> None:
    with pytest.raises(ValueError, match="base-session distributions require a prior close"):
        _calculate([100.0, 101.0], dividend=[1.0, 0.0])


def test_forward_index_is_return_equivalent_to_terminal_anchored_price() -> None:
    close = np.asarray([100.0, 103.0, 101.0])
    result = _calculate(close.tolist(), dividend=[0.0, 1.0, 0.0])
    terminal_anchored = result.total_return_index * (
        close[-1] / result.total_return_index[-1]
    )

    np.testing.assert_allclose(
        result.total_return_index[1:] / result.total_return_index[:-1],
        terminal_anchored[1:] / terminal_anchored[:-1],
    )


@pytest.mark.parametrize(
    ("close", "dividend", "message"),
    [
        ([100.0, 0.0], [0.0, 0.0], "prices must be positive"),
        ([100.0, 101.0], [0.0, -1.0], "distributions must be nonnegative"),
        ([100.0, float("nan")], [0.0, 0.0], "inputs must be finite"),
    ],
)
def test_invalid_price_or_distribution_fails_closed(
    close: list[float], dividend: list[float], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _calculate(close, dividend=dividend)
