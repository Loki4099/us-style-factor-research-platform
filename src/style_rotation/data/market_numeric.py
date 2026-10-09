"""Field-specific representation tolerance, never a corporate-action override."""

import numpy as np

POLICY = "market_numeric.v1"
VOLUME_FIELDS = {"volume", "volume_as_traded", "volume_provider_split_normalized"}
ACTION_FIELDS = {"cash_dividend", "capital_gain_distribution", "security_distribution_value", "split_ratio"}


def numeric_equal(field, left, right):
    a, b = np.asarray(left, dtype=float), np.asarray(right, dtype=float)
    if a.shape != b.shape or not (np.isfinite(a).all() and np.isfinite(b).all()):
        return False
    scale = np.maximum(np.abs(a), np.abs(b))
    if field in VOLUME_FIELDS:
        bound = np.minimum(0.001, 5.1e-11 + 1e-12 * scale)
    elif field == "split_ratio":
        bound = 8 * np.spacing(scale)
    elif field in ACTION_FIELDS:
        bound = 5.1e-12 + 64 * np.spacing(scale)
    else:
        bound = 5.1e-11 + 1e-11 * scale
    # Absence/presence is an economic fact, even for tiny cash distributions.
    if field in ACTION_FIELDS and not np.array_equal(a == 0, b == 0):
        return False
    return bool(np.all(np.abs(a - b) <= bound))
