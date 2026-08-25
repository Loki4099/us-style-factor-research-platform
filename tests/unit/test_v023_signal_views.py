from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from style_rotation.v023.expression_runtime import ExpressionRuntime
from style_rotation.v023.signal_views import (
    CrossSectionalRankStep,
    SignalViewCompileRequest,
    SignedViewStep,
    compile_signal_view,
)


def test_signal_view_has_stable_context_bound_identity_and_executes() -> None:
    request = SignalViewCompileRequest(
        definition_id="core.total_return.w5",
        asset_type="etf",
        asset_context_fingerprint="a" * 64,
        transforms=(
            CrossSectionalRankStep(),
            SignedViewStep(direction=-1),
        ),
    )
    first = compile_signal_view(request)
    second = compile_signal_view(request)
    index = pd.MultiIndex.from_tuples(
        [("A", pd.Timestamp("2026-01-02")), ("B", pd.Timestamp("2026-01-02"))],
        names=["asset_id", "session_date"],
    )
    values = pd.Series([1.0, 2.0], index=index)

    output = ExpressionRuntime({request.definition_id: values}).evaluate(first.expression)

    assert first == second
    assert first.signal_view_id.startswith("signal_view.")
    assert isinstance(output, pd.Series)
    np.testing.assert_allclose(output.to_numpy(), [1.0, -1.0])


def test_signal_view_rejects_etf_use_of_stock_only_xs_factor() -> None:
    with pytest.raises(ValueError, match="incompatible with etf"):
        compile_signal_view(
            SignalViewCompileRequest(
                definition_id="xs.XS001_MOM_255_0",
                asset_type="etf",
                asset_context_fingerprint="b" * 64,
                transforms=(CrossSectionalRankStep(),),
            )
        )
