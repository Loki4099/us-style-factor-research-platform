from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pandas as pd
import pytest

from style_rotation.experiment.run_context import DeferredRunInputs, RunContextService
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
    load_factor_dataset,
)
from style_rotation.model import runtime as model
from style_rotation.runtime.reuse_cache import ByteFrameCache, ByteReuseCache, retained_bytes
from tests.unit.test_v024_factor_materialization import _inputs, _Publisher
from tests.unit.test_v024_run_context import ROOT, FakeAssetPoolBoundary, _pool, _request
from tests.unit.test_v024_signal_model_runtime import _security_signals


def test_lazy_role_reads_and_factor_binding_share_sources_without_mutation(tmp_path):
    boundary = FakeAssetPoolBoundary(_pool())
    service = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    context = service.resolve(_request())
    lazy = service.defer_required_inputs(context)
    assert boundary.load_calls == []
    calendar = lazy.frame("calendar")
    assert [c[1] for c in boundary.load_calls] == ["calendar"]
    expected = calendar.copy(deep=True)
    calendar.iloc[0, 0] = pd.Timestamp("1990-01-01")
    pd.testing.assert_frame_equal(lazy.frame("calendar"), expected)
    rebound = context.bind_factor_dataset_ids((uuid4(),))
    pd.testing.assert_frame_equal(
        service.defer_required_inputs(rebound).frame("calendar"), expected
    )
    assert len(boundary.load_calls) == 1
    # Independent returned views must not share writable numeric arrays.
    other = service.defer_required_inputs(context)
    other._frame_view("calendar").iloc[0, 0] = pd.Timestamp("1991-01-01")
    pd.testing.assert_frame_equal(
        service.defer_required_inputs(context).frame("calendar"), expected
    )


def test_source_revision_and_window_change_miss_role_cache(tmp_path):
    boundary = FakeAssetPoolBoundary(_pool())
    service = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    request = _request()
    context = service.resolve(request)
    service.defer_required_inputs(context).frame("calendar")
    changed_window = replace(request.window, input_history_start=pd.Timestamp("2006-12-28").date())
    other = service.resolve(replace(request, window=changed_window))
    service.defer_required_inputs(other).frame("calendar")
    assert len(boundary.load_calls) == 2


def test_factor_hit_never_loads_payload_and_public_frames_are_isolated(tmp_path):
    inputs = _inputs()
    service = FactorMaterializationService(_Publisher(), factor_root=tmp_path / "factors")
    request = FactorMaterializationRequest(definition_ids=("core.total_return.w5",))
    first = service.materialize(inputs, request)

    def forbidden(*args):
        pytest.fail("factor cache hit loaded input payload")

    lazy = DeferredRunInputs(SimpleNamespace(_load_input_role=forbidden), inputs.context)
    second = service.materialize(lazy, request)
    assert second.reused and first.dataset_revision_ids == second.dataset_revision_ids
    value = load_factor_dataset(second, "factor_value_daily")
    expected = value.copy(deep=True)
    value.loc[:, "value"] = -999.0
    pd.testing.assert_frame_equal(load_factor_dataset(second, "factor_value_daily"), expected)


def test_byte_caches_bound_memory_and_never_share_returned_values():
    frame = pd.DataFrame({"value": np.arange(50.0)})
    cache = ByteReuseCache(retained_bytes(frame) + 1)
    first, hit = cache.get_or_compute("a", lambda: frame)
    assert not hit
    first.iloc[0, 0] = 999
    second, hit = cache.get_or_compute("a", lambda: pytest.fail("miss"))
    assert hit and second.iloc[0, 0] == 0
    second.iloc[0, 0] = 888
    assert cache.get_or_compute("a", lambda: None)[0].iloc[0, 0] == 0
    cache.get_or_compute("b", lambda: frame)
    assert cache.evictions == 1 and cache.bytes <= cache.maximum_bytes
    tiny = ByteReuseCache(1)
    tiny.get_or_compute("a", lambda: frame)
    assert tiny.bytes == 0
    decoded = ByteFrameCache(retained_bytes(frame) + 1)
    decoded["a"] = frame
    decoded["b"] = frame.copy()
    assert list(decoded) == ["b"] and decoded.bytes <= decoded.maximum_bytes


def test_aligned_model_reuses_training_and_invalidates_actual_feature_change(tmp_path, monkeypatch):
    inputs, signals, signal_id = _security_signals(tmp_path)
    request = model.ModelRunRequest(
        "aligned-ridge",
        "ridge_cross_sectional_regression",
        (signal_id,),
        target_key="forward_rank_h5",
        training_preset_key="expanding_daily_ridge_alpha1_v1",
    )
    reference = model.ModelRuntime().run(inputs, signals, request)
    training = reference.training_context
    rows = pd.DataFrame(
        {
            "decision_id": pd.to_datetime(training.row_sessions).date,
            "security_sid": training.row_security_sids,
            "known_at": pd.to_datetime(training.feature_known_at, utc=True),
            signal_id: training.features[:, 0],
        }
    )
    cache = ByteReuseCache(32 * 1024**2)
    original = model._run_supervised
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(model, "_run_supervised", counted)
    first = model.run_aligned_supervised_model(
        inputs, request, rows, input_fingerprint="a" * 64, reuse_cache=cache
    )
    expected = first.scores.copy(deep=True)
    first.scores.loc[:, "score"] = -999.0
    if first.training_context.features.flags.writeable:
        first.training_context.features[:] = 999
    else:
        with pytest.raises(ValueError):
            first.training_context.features[:] = 999
    second = model.run_aligned_supervised_model(
        inputs, request, rows, input_fingerprint="a" * 64, reuse_cache=cache
    )
    assert second.reused and len(calls) == 1
    pd.testing.assert_frame_equal(second.scores, expected)
    np.testing.assert_allclose(second.scores.score, reference.scores.score, equal_nan=True)
    changed = rows.copy()
    changed[signal_id] *= -1
    third = model.run_aligned_supervised_model(
        inputs, request, changed, input_fingerprint="a" * 64, reuse_cache=cache
    )
    assert not third.reused and len(calls) == 2
    newer = replace(request, model_member_id="changed-model")
    model.run_aligned_supervised_model(
        inputs, newer, rows, input_fingerprint="a" * 64, reuse_cache=cache
    )
    assert len(calls) == 3
    # New lineage even with identical values is a new fixed input.
    model.run_aligned_supervised_model(
        inputs, request, rows, input_fingerprint="b" * 64, reuse_cache=cache
    )
    assert len(calls) == 4


def test_native_model_cache_is_bounded_and_returned_result_cannot_poison_it(tmp_path):
    inputs, signals, signal_id = _security_signals(tmp_path)
    request = model.ModelRunRequest("identity", "single_signal_identity", (signal_id,))
    runtime = model.ModelRuntime()
    first = runtime.run(inputs, signals, request)
    expected = first.scores.copy(deep=True)
    first.scores.loc[:, "score"] = -999
    if first.training_context.features.flags.writeable:
        first.training_context.features[:] = 999
    else:
        with pytest.raises(ValueError):
            first.training_context.features[:] = 999
    second = runtime.run(inputs, signals, request)
    assert second.reused
    pd.testing.assert_frame_equal(second.scores, expected)
    tiny = model.ModelRuntime(maximum_cache_bytes=1)
    tiny.run(inputs, signals, request)
    assert not tiny.run(inputs, signals, request).reused
    assert not tiny._results and not tiny._shared_batches
