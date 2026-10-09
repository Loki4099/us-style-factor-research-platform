"""One share-coordinate conversion for price, cash and inverse volume units."""

import numpy as np


def align_share_coordinate(left, right):
    """Align overlapping rows; never alter as-traded facts or action ratios."""
    key = "close_provider_split_normalized"
    if key not in left or key not in right:
        return right.copy()
    a, b = left[key].to_numpy(dtype=float), right[key].to_numpy(dtype=float)
    if not (np.isfinite(a).all() and np.isfinite(b).all() and (a > 0).all() and (b > 0).all()):
        raise ValueError("market_coordinate_invalid_price")
    scale = a[-1] / b[-1]
    result = right.copy()
    for base in ("open", "high", "low", "close"):
        column = base + "_provider_split_normalized"
        if (column in left) != (column in right):
            raise ValueError("market_coordinate_schema_differs")
        if column in right:
            converted = right[column].to_numpy(dtype=float) * scale
            if not np.allclose(
                left[column].to_numpy(dtype=float), converted, rtol=1e-10, atol=1e-10
            ):
                raise ValueError("market_coordinate_not_constant")
            result[column] = converted
    for column in ("cash_dividend", "capital_gain_distribution", "security_distribution_value"):
        if column in result:
            result[column] *= scale
    if "volume_provider_split_normalized" in result:
        result["volume_provider_split_normalized"] /= scale
    return result
