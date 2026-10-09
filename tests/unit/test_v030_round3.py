from dataclasses import replace
from datetime import date, timedelta
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from style_rotation.data import ready_market
from style_rotation.data.asset_availability import slice_availability
from style_rotation.experiment.framework_snapshot import FrozenSnapshotAssets, _PinnedAssetReader
from style_rotation.runtime.freshness import FreshnessInputs
from style_rotation.runtime.pipeline_worker import PipelineWorker
from tests.unit.test_v025_framework_session import service as service
from tests.unit.test_v030_compile_snapshot import bundle
from tests.unit.test_v030_ready_market import reference


def test_pinned_wrapper_batches_once_and_preserves_order(service):
    _, snapshot = bundle(service)
    evidence = snapshot.investment("investment")
    refs = tuple(i.reference for i in evidence.asset_inputs)
    source = Mock()
    source.availability_many.return_value = evidence.asset_inputs
    reader = _PinnedAssetReader(source)
    assert (
        reader.availability_many(refs, sessions=evidence.qualification.sessions)
        == evidence.asset_inputs
    )
    assert (
        reader.availability_many(refs[::-1], sessions=evidence.qualification.sessions)
        == evidence.asset_inputs[::-1]
    )
    source.availability_many.assert_called_once()
    source.read_security.assert_not_called()


def test_frozen_factor_reuses_admission_but_rejects_undeclared_window(service):
    _, snapshot = bundle(service)
    evidence = snapshot.investment("investment")
    source = Mock()
    reader = FrozenSnapshotAssets(source, snapshot)
    refs = tuple(i.reference for i in evidence.asset_inputs)
    days = evidence.qualification.sessions[1:]
    assert reader.availability_many(refs, sessions=days) == tuple(
        slice_availability(i, sessions=days) for i in evidence.asset_inputs
    )
    source.read_security.assert_not_called()
    source.availability_many.assert_not_called()
    with pytest.raises(ValueError, match="window_differs"):
        reader.availability_many(refs, sessions=(days[-1] + timedelta(days=1),))
    with pytest.raises(ValueError, match="not_declared"):
        reader.availability_many((replace(refs[0], status=None),), sessions=days)


def test_initial_slow_maintenance_does_not_block_product_or_member_dispatch(tmp_path):
    worker = PipelineWorker(
        SimpleNamespace(state=SimpleNamespace(runtime_engine=Mock(), runtime_output=tmp_path)),
        "unused",
    )
    started, finished = Event(), Event()
    ran = []

    def maintenance(**_):
        started.set()
        assert finished.wait(3)

    def operation(kind):
        def run(**_):
            assert started.wait(2)
            ran.append(kind)
            if len(ran) == 3:
                worker.stop.set()
                finished.set()

        return run

    worker.cycle = maintenance
    worker.run_recommendations = operation("recommendation")
    worker.run_backtests = operation("backtest")
    worker.run_membership = operation("membership")
    worker._continuous_cycles({})
    assert set(ran) == {"recommendation", "backtest", "membership"}


def test_freshness_batch_reuses_configuration_but_next_request_sees_revision(monkeypatch):
    calls = []
    current = [1]

    def candidate(engine, **kwargs):
        calls.append(kwargs)
        return dict(revision=current[0], configuration=kwargs.get("configuration"))

    monkeypatch.setattr("style_rotation.product.run_revision.candidate_inputs", candidate)
    batch = FreshnessInputs(None)
    first = batch.resolve({"factor": "a"})
    assert batch.resolve({"factor": "a"}) == first
    assert len(calls) == 2
    assert calls[1]["snapshot"] == batch.snapshot
    current[0] = 2
    assert FreshnessInputs(None).resolve({"factor": "a"}) != first


def test_pending_preparation_batches_sources_and_never_reads_verified_asset(monkeypatch):
    first = reference()
    second = replace(first, parts=(replace(first.parts[0], revision_fingerprint="b" * 64),))
    monkeypatch.setattr(ready_market, "_verified_batch", lambda *a: {ready_market.key_for(first)})
    loaded, published = [], []
    payload = object()

    def frames(refs):
        loaded.extend(refs)
        for ref in refs:
            yield ref, payload

    def prepare(service, ref, *, _source_frame):
        assert _source_frame is payload
        published.append(ref)
        return {"status": "published"}

    monkeypatch.setattr(ready_market, "prepare_security", prepare)
    result = ready_market.prepare_pending(
        SimpleNamespace(iter_security_frames=frames), (first, second)
    )
    assert result == dict(reused=1, published=1, blocked=[])
    assert published == [second]
    assert len(loaded) == 1 and loaded[0].as_of == date.max


def test_ready_batch_missing_marker_remains_an_error(monkeypatch):
    monkeypatch.setattr(ready_market, "_verified_batch", lambda *a: set())
    with pytest.raises(LookupError, match="not_ready"):
        ready_market.verify_ready_many(None, (reference(),))


def test_actual_compile_resolves_snapshot_window_once(service, monkeypatch):
    from style_rotation.experiment import framework_snapshot

    draft, _ = bundle(service)
    original = framework_snapshot.resolve_snapshot_window
    calls = []

    def resolve(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(framework_snapshot, "resolve_snapshot_window", resolve)
    compiled = service.compile_unified(draft, actor="round3-window")
    assert compiled.compiled_id in service.plans
    assert len(calls) == 1


def test_qualification_replay_reuses_only_identical_immutable_evidence(service, monkeypatch):
    from collections import OrderedDict

    from style_rotation.experiment import unified_eligibility as eligibility

    _, snapshot = bundle(service)
    q = snapshot.investment("investment").qualification
    original = eligibility._qualify_investment
    calls = []

    def qualify(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(eligibility, "_qualification_cache", OrderedDict())
    monkeypatch.setattr(eligibility, "_qualify_investment", qualify)
    policy = dict(
        sessions=q.sessions,
        factor_history_sessions=q.factor_history_sessions,
        model_readiness_sessions=q.model_readiness_sessions,
    )
    first = eligibility.qualify_investment(q.selection, q.availability, **policy)
    assert eligibility.qualify_investment(q.selection, q.availability, **policy) is first
    assert len(calls) == 1
    changed = dict(policy, factor_history_sessions=q.factor_history_sessions + 1)
    eligibility.qualify_investment(q.selection, q.availability, **changed)
    assert len(calls) == 2


def test_status_summary_preserves_missing_counts_without_legacy_inventory():
    from contextlib import nullcontext
    from unittest.mock import MagicMock
    from uuid import UUID

    from style_rotation.data.status_review import review_member_status

    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.begin.side_effect = lambda: nullcontext(connection)
    connection.execution_options.return_value = connection
    connection.execute.return_value.mappings.return_value.all.return_value = [
        dict(
            security_sid=UUID(int=1),
            security_key="one",
            has_listing=True,
            has_direct_price_head=True,
            legacy_state_rows=0,
            has_lifecycle_evidence=False,
        )
    ]
    engine = SimpleNamespace(
        url=SimpleNamespace(database="style_rotation_v030_candidate"),
        connect=lambda: connection,
    )
    pool = SimpleNamespace(
        membership_mode="fixed_research_selection",
        asset_states=(SimpleNamespace(security_sid=UUID(int=1)),),
    )
    pool.universe_key = "fixture_etf"
    pool.universe_definition_id = UUID(int=22)
    reference = SimpleNamespace(coverage_start=date(2020, 1, 1), coverage_end=date(2020, 2, 1),
        fingerprint="a" * 64, timeline=lambda **kw: (SimpleNamespace(security_sid=UUID(int=1)),))
    assets = SimpleNamespace(membership_reference=lambda universe: reference)
    result = review_member_status(engine, assets, pool, detailed=False)
    assert result["membership_reference_fingerprint"] == reference.fingerprint
    assert result["summary"]["missing_status_identities"] == 1
    assert result["summary"]["priced_without_status"] == 1
    assert result["detailed_inventory"] is False
    sql = str(connection.execute.call_args.args[0])
    assert "research_asset_state_interval" not in sql
    assert "production_eligibility_snapshot" not in sql


def test_complete_product_workflows_are_exclusive_but_maintenance_is_independent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    worker = PipelineWorker(
        SimpleNamespace(state=SimpleNamespace(runtime_engine=Mock(), runtime_output=tmp_path)),
        "unused",
    )
    inside, release, second_entered, second_waiting = Event(), Event(), Event(), Event()
    first_timing = {"workflow_queue_seconds": 0.0}
    second_timing = {"workflow_queue_seconds": 0.0}

    def first():
        with worker.workflow_slot(True, first_timing):
            inside.set()
            assert release.wait(3)

    def second():
        assert inside.wait(2)
        second_waiting.set()
        with worker.workflow_slot(True, second_timing):
            second_entered.set()

    with ThreadPoolExecutor(max_workers=2) as executor:
        a = executor.submit(first)
        b = executor.submit(second)
        try:
            assert inside.wait(2)
            assert second_waiting.wait(2)
            assert not second_entered.wait(0.1)
            with worker.workflow_slot(False, {}):
                assert not second_entered.is_set()
        finally:
            release.set()
        a.result()
        b.result()
    assert second_entered.is_set()
    assert second_timing["workflow_queue_seconds"] >= 0.1


def test_waiting_workflow_responds_to_stop_and_exception_releases_slot(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    worker = PipelineWorker(
        SimpleNamespace(state=SimpleNamespace(runtime_engine=Mock(), runtime_output=tmp_path)),
        "unused",
    )
    with pytest.raises(ValueError, match="fixture"):
        with worker.workflow_slot(True, {"workflow_queue_seconds": 0.0}):
            raise ValueError("fixture")
    assert worker.workflow_lock.acquire(blocking=False)
    waiting = Event()

    def wait():
        waiting.set()
        with worker.workflow_slot(True, {"workflow_queue_seconds": 0.0}):
            pytest.fail("stopped waiter entered computation")

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(wait)
        assert waiting.wait(1)
        worker.stop.set()
        with pytest.raises(RuntimeError, match="worker_stopped_waiting"):
            future.result(timeout=2)
    assert worker.workflow_lock.locked()
    worker.workflow_lock.release()
