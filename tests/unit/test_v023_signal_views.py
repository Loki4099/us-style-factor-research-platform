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


def test_rank_direction_and_signed_direction_share_canonical_identity() -> None:
    embedded = compile_signal_view(
        SignalViewCompileRequest(
            definition_id="core.total_return.w5",
            asset_type="etf",
            asset_context_fingerprint="e" * 64,
            transforms=(CrossSectionalRankStep(direction=-1),),
        )
    )
    explicit = compile_signal_view(
        SignalViewCompileRequest(
            definition_id="core.total_return.w5",
            asset_type="etf",
            asset_context_fingerprint="e" * 64,
            transforms=(
                CrossSectionalRankStep(direction=1),
                SignedViewStep(direction=-1),
            ),
        )
    )

    assert embedded.signal_fingerprint == explicit.signal_fingerprint
    assert embedded.transform_document == (
        {"transform": "cs_rank", "direction": 1},
        {"transform": "signed_view", "direction": -1},
    )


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


def test_context_signal_view_requires_explicit_broadcast_and_executes_signed_view() -> None:
    base = {
        "definition_id": "context.RSP_SPY_REL_LOGRET_63",
        "asset_type": "stock",
        "asset_context_fingerprint": "c" * 64,
        "transforms": (SignedViewStep(direction=-1),),
    }
    with pytest.raises(ValueError, match="BroadcastContextToAssetPanel"):
        compile_signal_view(SignalViewCompileRequest(**base))

    compiled = compile_signal_view(
        SignalViewCompileRequest(**base, broadcast_context=True)
    )
    index = pd.MultiIndex.from_tuples(
        [("A", pd.Timestamp("2026-01-02")), ("B", pd.Timestamp("2026-01-02"))],
        names=["asset_id", "session_date"],
    )
    broadcast_values = pd.Series([0.05, 0.05], index=index)
    output = ExpressionRuntime(
        {"context.RSP_SPY_REL_LOGRET_63": broadcast_values}
    ).evaluate(compiled.expression)

    assert compiled.context_broadcast_policy is not None
    assert compiled.context_broadcast_policy.cross_session_fill is False
    assert compiled.expression.args[0].params["adapter"] == (
        "BroadcastContextToAssetPanel"
    )
    assert isinstance(output, pd.Series)
    np.testing.assert_allclose(output.to_numpy(), [-0.05, -0.05])


def test_context_signal_view_rejects_cross_sectional_transforms() -> None:
    with pytest.raises(ValueError, match="cannot use cross-sectional"):
        compile_signal_view(
            SignalViewCompileRequest(
                definition_id="context.RSP_SPY_REL_LOGRET_63",
                asset_type="etf",
                asset_context_fingerprint="e" * 64,
                transforms=(CrossSectionalRankStep(),),
                broadcast_context=True,
            )
        )


def test_non_context_signal_view_rejects_context_broadcast_flag() -> None:
    with pytest.raises(ValueError, match="only to Context"):
        compile_signal_view(
            SignalViewCompileRequest(
                definition_id="core.total_return.w5",
                asset_type="stock",
                asset_context_fingerprint="d" * 64,
                transforms=(SignedViewStep(direction=1),),
                broadcast_context=True,
            )
        )
