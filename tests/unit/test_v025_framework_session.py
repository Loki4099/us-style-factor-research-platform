from concurrent.futures import ThreadPoolExecutor
from datetime import date
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.experiment.framework_session import (
    FrameworkDraft,
    FrameworkSessionService,
    FrameworkSubmit,
)
from style_rotation.experiment.run_context import RunContextService
from style_rotation.factor.materialization import FactorMaterializationService
from style_rotation.signal.materialization import SignalMaterializationService
from tests.unit.test_v024_wp6_api_contract import _Reader
from tests.unit.test_v025_framework_inputs import ROOT, Boundary, _Publisher, draft
from tests.unit.test_v025_framework_runtime import fixture


@pytest.fixture
def service(tmp_path):
    boundary = Boundary()
    boundary.inputs = fixture()[1]
    contexts = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    with ThreadPoolExecutor(max_workers=1) as lane:
        yield FrameworkSessionService(
            boundary,
            contexts,
            FactorMaterializationService(_Publisher(), factor_root=tmp_path / "factors"),
            SignalMaterializationService(cache_root=tmp_path / "signals"),
            data_root=tmp_path,
            execution_lane=lane,
        )


def request():
    doc = draft()
    doc["branches"][0]["rule"]["minimum_reference_observations"] = 3
    doc["branches"][0]["frequencies"] = ["daily"]
    return FrameworkDraft(selection=doc, start=date(2007, 1, 2), end=date(2007, 1, 10))


def test_compile_submit_result_actor_isolation_and_idempotency(service):
    compiled = service.compile(request(), actor="one")
    assert compiled.branch_count == 2
    assert service.compile(request(), actor="one").compiled_id == compiled.compiled_id
    submit = FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4())
    with pytest.raises(LookupError):
        service.submit(submit, actor="other")
    task = service.submit(submit, actor="one")
    assert service.submit(submit, actor="one").task_id == task.task_id
    service.lane.submit(lambda: None).result(timeout=20)
    assert service.get(task.task_id, actor="one").status == "completed"
    result = service.result(task.task_id, actor="one")
    assert len(result.paths) == 2
    evidence = service.evidence(task.task_id, result.paths[0].result_id, actor="one")
    assert evidence.targets and evidence.daily_path
    with pytest.raises(LookupError):
        service.get(task.task_id, actor="other")
    service.release(task.task_id, actor="one")
    with pytest.raises(LookupError):
        service.get(task.task_id, actor="one")


def test_framework_uses_shared_serial_lane_and_cancellation(service):
    gate = Event()
    future = service.lane.submit(lambda: gate.wait(10))
    compiled = service.compile(request(), actor="one")
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
    )
    assert service.get(task.task_id, actor="one").status == "queued"
    service.cancel(task.task_id, actor="one")
    gate.set()
    future.result(timeout=5)
    service.lane.submit(lambda: None).result(timeout=10)
    assert service.get(task.task_id, actor="one").status == "cancelled"
    assert task.task_id not in service.results


def test_http_expired_session_and_validation_are_terminal(service):
    with TestClient(create_app(_Reader(), framework_sessions=service)) as client:
        assert client.get(f"/api/v2/current/framework/tasks/{uuid4()}").status_code == 404
        bad = request().model_dump(mode="json")
        bad["selection"]["branches"][0]["triggered_target_exposure_percent"] = 101
        assert client.post("/api/v2/current/framework/compilations", json=bad).status_code == 422
        result = client.post(
            "/api/v2/current/framework/compilations", json=request().model_dump(mode="json")
        )
        assert result.status_code == 201, result.text
        task = client.post(
            "/api/v2/current/framework/tasks",
            json={"compiled_id": result.json()["compiled_id"], "submission_key": str(uuid4())},
        )
        assert task.status_code == 202, task.text
        service.lane.submit(lambda: None).result(timeout=20)
        assert (
            client.get(
                f"/api/v2/current/framework/tasks/{task.json()['task_id']}/result"
            ).status_code
            == 200
        )


def test_window_outside_coverage_and_missing_sources_rejected(service):
    with pytest.raises(ValueError, match="coverage"):
        service.compile(request().model_copy(update={"end": date(2099, 1, 1)}), actor="one")
    bad = request().model_dump()
    bad["selection"]["branches"][0]["signals"]["sources"] = []
    with pytest.raises(ValueError):
        FrameworkDraft.model_validate(bad)


def test_source_subject_inception_overrides_broader_pool_coverage(service):
    from dataclasses import replace

    boundary = service.pools
    boundary.pool = replace(
        boundary.pool,
        asset_states=tuple(
            replace(s, effective_from=date(2006, 12, 21)) if s.security_key == "fixture-0" else s
            for s in boundary.pool.asset_states
        ),
    )
    compiled = service.compile(request(), actor="one")
    assert compiled.history_start == date(2006, 12, 21)
    assert service.plans[compiled.compiled_id].window.input_history_start == compiled.history_start


def test_default_window_is_earliest_and_date_error_reaches_browser(service):
    automatic = service.compile(
        request().model_copy(update={"start": None, "end": None}), actor="one"
    )
    assert automatic.start < date(2007, 1, 2)
    with TestClient(create_app(_Reader(), framework_sessions=service)) as client:
        payload = request().model_dump(mode="json")
        payload["start"] = "1900-01-01"
        response = client.post("/api/v2/current/framework/compilations", json=payload)
        assert response.status_code == 422
        details = response.json()["details"]
        assert details["earliest_start"] == str(automatic.start)
        assert details["latest_end"] == str(automatic.end)
        assert details["field"] == "window"


def test_market_profile_is_bound_to_selected_asset_and_preserves_missing_volume(
    service, monkeypatch
):
    from style_rotation.api.asset_market import read_asset_market

    pool = service.pools.resolve(
        profile="research_backtest",
        activation_channel=request().selection.investment.activation_channel,
    )
    sid = pool.asset_states[0].security_sid
    original = service.pools.load_dataset

    def missing_volume(*args, **kwargs):
        frame = original(*args, **kwargs).copy()
        chosen = frame.index[frame.security_sid.astype(str) == str(sid)]
        frame.loc[chosen[0], "volume_provider_split_normalized"] = float("nan")
        return frame

    monkeypatch.setattr(service.pools, "load_dataset", missing_volume)
    result = read_asset_market(
        service.pools, service.data_root, request().selection.investment.activation_channel, sid
    )
    assert result.security_sid == sid
    assert result.bars
    assert result.bars[0].volume is None
    assert any(bar.volume is not None and bar.volume > 0 for bar in result.bars[1:])
    assert all(bar.close > 0 for bar in result.bars)
    with pytest.raises(LookupError):
        read_asset_market(
            service.pools,
            service.data_root,
            request().selection.investment.activation_channel,
            uuid4(),
        )


def test_automatic_window_discloses_signal_gaps_and_custom_window_is_not_silently_shortened(
    service, monkeypatch
):
    import style_rotation.experiment.framework_session as sessions
    from style_rotation.experiment.framework_runtime import PreparedFrameworkExecution

    doc, bundle, scores = fixture()
    doc["branches"][1]["signals"]["sources"][0]["selection"] = {
        "mode": "all_pool",
        "subject_keys": [],
    }
    scores["cross_sectional"].loc[
        scores["cross_sectional"].decision_id == date(2007, 1, 3), "score"
    ] = float("nan")
    monkeypatch.setattr(
        sessions,
        "prepare_framework_execution",
        lambda *a, **k: PreparedFrameworkExecution(bundle, scores, "a" * 64, {}),
    )
    compiled = service.compile(FrameworkDraft(selection=doc, end=date(2007, 1, 10)), actor="one")
    assert compiled.start == date(2007, 1, 4)
    assert "2007-01-03" in compiled.window_notes[0]
    with pytest.raises(ValueError, match="framework_window_outside_ready_coverage:2007-01-04"):
        service.compile(
            FrameworkDraft(selection=doc, start=date(2007, 1, 2), end=date(2007, 1, 10)),
            actor="one",
        )


def test_market_profile_uses_bound_listing_and_asset_own_history(service, monkeypatch):
    import pandas as pd

    from style_rotation.api.asset_market import read_asset_market

    channel = request().selection.investment.activation_channel
    pool = service.pools.resolve(profile="research_backtest", activation_channel=channel)
    member = pool.asset_states[0]
    calls = []

    def history(*args, **kwargs):
        calls.append(kwargs)
        return pd.DataFrame(
            {
                "security_sid": [str(member.security_sid)] * 2,
                "session_date": [date(2000, 1, 3), date(2000, 1, 4)],
                "close_adj": [10.0, 11.0],
                "volume_provider_split_normalized": [100.0, 200.0],
            }
        )

    monkeypatch.setattr(service.pools, "load_dataset", history)
    result = read_asset_market(service.pools, service.data_root, channel, member.security_sid)
    assert result.bars[-1].session_date == date(2000, 1, 4)
    assert calls[0]["dataset_subject_key"] == str(member.listing_sid)
    assert calls[0]["enforce_asset_state"] is False
    assert "reference_security_key" not in calls[0]


def test_window_does_not_wait_for_execution_lane_or_materialize(service, monkeypatch):
    import style_rotation.experiment.framework_session as sessions

    def forbidden(*args, **kwargs):
        raise AssertionError("date discovery must not materialize signals")

    monkeypatch.setattr(sessions, "prepare_framework_execution", forbidden)
    monkeypatch.setattr(service.resolver, "resolve", forbidden)
    gate = Event()
    pending = service.lane.submit(lambda: gate.wait(10))
    try:
        result = service.window(request())
        assert result.start == date(2007, 1, 2)
        assert result.end == date(2007, 1, 10)
        assert not pending.done()
        assert not service.plans
    finally:
        gate.set()


def test_source_readiness_reports_system_data_failure(service, monkeypatch):
    def missing(*args, **kwargs):
        raise ValueError("dataset_manifest_missing")

    monkeypatch.setattr(service.pools, "verify_dependencies", missing, raising=False)
    with TestClient(create_app(_Reader(), framework_sessions=service)) as client:
        response = client.get("/api/v2/current/framework/source-readiness/research_fixture")
    assert response.status_code == 503
    assert response.json()["code"] == "framework_data_unavailable"


def test_result_detail_uses_evaluation_and_export_preserves_evidence(service):
    compiled = service.compile(request(), actor="one")
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
    )
    service.lane.submit(lambda: None).result(timeout=20)
    summary = service.result(task.task_id, actor="one")
    runtime = service.results[task.task_id]
    for item, evaluation, backtest in zip(
        summary.paths, runtime.evaluations, runtime.backtests, strict=True
    ):
        detail = service.detail(task.task_id, item.result_id, actor="one", max_points=10)
        full = next(w for w in detail.performance.windows if w.window_key == "full_history")
        metrics = {m.metric_key: m.value for m in full.metrics if m.scope == "strategy"}
        assert item.cagr == metrics["cagr"]
        assert item.sharpe_ratio == metrics["sharpe_ratio"]
        assert item.maximum_drawdown == metrics["maximum_drawdown"]
        assert detail.evaluation_id == evaluation.evaluation_id
        assert evaluation.backtest_result_id == backtest.result_id
        assert detail.performance.returned_path_points <= 10
        assert len(detail.performance.windows) == 4
        assert any(w.availability_status == "excluded" for w in detail.performance.windows)
        assert detail.configuration == request()
        assert detail.provenance["run_context_id"] == backtest.target_plan.run_context_id
        evidence = service.evidence(task.task_id, item.result_id, actor="one")
        assert len(evidence.trades) == len(backtest.trades)
        assert len(evidence.holdings) == len(backtest.holdings)
        assert len(evidence.metrics) == len(evaluation.metrics)
        assert evidence.evaluation_fingerprint == detail.evaluation_fingerprint
        assert evidence.configuration == detail.configuration
        assert "daily_path" not in detail.model_dump()
        with pytest.raises(LookupError):
            service.detail(task.task_id, item.result_id, actor="other")
    assert runtime.evaluations[0].evaluation_id != runtime.evaluations[1].evaluation_id


def test_detail_http_bounds_and_metrics(service):
    with TestClient(create_app(_Reader(), framework_sessions=service)) as client:
        compiled = client.post(
            "/api/v2/current/framework/compilations", json=request().model_dump(mode="json")
        ).json()
        task = client.post(
            "/api/v2/current/framework/tasks",
            json={"compiled_id": compiled["compiled_id"], "submission_key": str(uuid4())},
        ).json()
        service.lane.submit(lambda: None).result(timeout=20)
        base = f"/api/v2/current/framework/tasks/{task['task_id']}/result"
        summary = client.get(base).json()
        url = base + "/" + summary["paths"][0]["result_id"] + "/detail"
        detail = client.get(url + "?max_points=10")
        assert detail.status_code == 200, detail.text
        assert len(detail.json()["performance"]["windows"]) == 4
        assert client.get(url + "?max_points=1").status_code == 422
        assert client.get(url + "?max_points=2001").status_code == 422


def test_task_snapshot_is_immutable_when_later_draft_changes(service):
    original = request()
    compiled = service.compile(original, actor="one")
    first = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
    )
    service.lane.submit(lambda: None).result(timeout=20)
    second_request = request().model_copy(update={"maximum_signal_age_days": 7})
    service.compile(second_request, actor="one")
    detail = service.task_detail(first.task_id, actor="one")
    assert detail.configuration.maximum_signal_age_days == 10
    assert detail.compiled.fingerprint == compiled.fingerprint
    assert detail.task.attempt_count == 1
    assert detail.task.revision > 1
    assert detail.attempts[0].status == "completed"
    assert detail.stages


def test_incomplete_preserves_successful_cost_path_and_blocks_promotion(service, monkeypatch):
    import style_rotation.experiment.framework_runtime as module

    original = module.run_investment_target_plan

    def fail_stress(inputs, plan, request, **kwargs):
        if request.cost_profile_key == "stress_20bps_per_side":
            raise ValueError("fixture_invalid_stress_path")
        return original(inputs, plan, request, **kwargs)

    monkeypatch.setattr(module, "run_investment_target_plan", fail_stress)
    compiled = service.compile(request(), actor="one")
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
    )
    service.lane.submit(lambda: None).result(timeout=20)
    state = service.get(task.task_id, actor="one")
    assert state.status == "incomplete" and state.result_available
    assert state.successful_branch_count == state.failed_branch_count == 1
    assert not state.product_promotion_allowed and not state.retry_available
    result = service.result(task.task_id, actor="one")
    assert len(result.paths) == 1
    assert service.evidence(task.task_id, result.paths[0].result_id, actor="one").daily_path
    assert service.task_detail(task.task_id, actor="one").branch_failures
    with pytest.raises(ValueError, match="retry_is_not_available"):
        service.retry(task.task_id, actor="one")


def test_transient_failure_retries_same_plan_once_and_preserves_attempts(service, monkeypatch):
    import style_rotation.experiment.framework_session as module

    original = module.run_framework_experiment
    calls = []

    def transient(selection, **kwargs):
        calls.append(selection)
        if len(calls) == 1:
            raise ConnectionError("fixture_connection_unavailable")
        return original(selection, **kwargs)

    monkeypatch.setattr(module, "run_framework_experiment", transient)
    compiled = service.compile(request(), actor="one")
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
    )
    service.lane.submit(lambda: None).result(timeout=20)
    failed = service.get(task.task_id, actor="one")
    assert failed.status == "failed" and failed.retry_available
    assert failed.failure.kind == "infrastructure"
    service.retry(task.task_id, actor="one")
    service.lane.submit(lambda: None).result(timeout=20)
    finished = service.task_detail(task.task_id, actor="one")
    assert finished.task.status == "completed"
    assert finished.task.attempt_count == 2
    assert [a.status for a in finished.attempts] == ["failed", "completed"]
    assert calls[0] == calls[1] == request().selection
    with pytest.raises(ValueError, match="retry_is_not_available"):
        service.retry(task.task_id, actor="one")


def test_queued_cancel_is_immediate_and_shared_plan_survives_release(service):
    compiled = service.compile(request(), actor="one")
    gate = Event()
    blocked = service.lane.submit(lambda: gate.wait(10))
    a = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
    )
    b = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
    )
    assert service.cancel(a.task_id, actor="one").status == "cancelled"
    service.release(a.task_id, actor="one")
    assert compiled.compiled_id in service.plans
    with pytest.raises(ValueError, match="references"):
        service.release_compilation(compiled.compiled_id, actor="one")
    gate.set()
    blocked.result(timeout=10)
    service.lane.submit(lambda: None).result(timeout=20)
    assert service.get(b.task_id, actor="one").status == "completed"
    service.release(b.task_id, actor="one")
    assert compiled.compiled_id not in service.plans


def test_etag_and_task_snapshot_http(service):
    with TestClient(create_app(_Reader(), framework_sessions=service)) as client:
        compiled = client.post(
            "/api/v2/current/framework/compilations", json=request().model_dump(mode="json")
        ).json()
        task = client.post(
            "/api/v2/current/framework/tasks",
            json={"compiled_id": compiled["compiled_id"], "submission_key": str(uuid4())},
        ).json()
        service.lane.submit(lambda: None).result(timeout=20)
        url = f"/api/v2/current/framework/tasks/{task['task_id']}"
        response = client.get(url)
        assert response.headers["etag"]
        assert (
            client.get(url, headers={"If-None-Match": response.headers["etag"]}).status_code == 304
        )
        detail = client.get(url + "/detail").json()
        assert detail["configuration"] == request().model_dump(mode="json")
        assert detail["attempts"][0]["status"] == "completed"
        assert len(client.get("/api/v2/current/framework/tasks").json()) == 1
        assert client.post(url + "/retry").status_code == 409


def test_identical_compile_returns_cached_plan_without_preflight_repetition(service, monkeypatch):
    compiled = service.compile(request(), actor="one")
    # Resolver still pins current revision before lookup; equal identity reuses the plan.
    count = len(service.plans)
    assert service.compile(request(), actor="one").compiled_id == compiled.compiled_id
    assert len(service.plans) == count
    service.release_compilation(compiled.compiled_id, actor="one")
    with pytest.raises(LookupError):
        service.submit(
            FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
        )


def test_running_cancel_is_not_swallowed_as_branch_failure(service, monkeypatch):
    import style_rotation.experiment.framework_runtime as module

    original = module.run_investment_target_plan
    entered, resume = Event(), Event()

    def boundary(*args, **kwargs):
        entered.set()
        assert resume.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "run_investment_target_plan", boundary)
    compiled = service.compile(request(), actor="one")
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
    )
    try:
        assert entered.wait(10)
        assert service.cancel(task.task_id, actor="one").cancellation_requested
    finally:
        resume.set()
    service.lane.submit(lambda: None).result(timeout=20)
    detail = service.task_detail(task.task_id, actor="one")
    assert detail.task.status == "cancelled" and detail.task.retry_available
    assert not detail.task.result_available
    assert detail.events[-1].status == "cancelled"
    assert detail.attempts[0].stages[-1].status == "cancelled"


def test_shared_input_cache_evicts_only_after_last_compilation_reference(service, monkeypatch):
    evicted = []
    monkeypatch.setattr(service.contexts, "evict_required_inputs", evicted.append)
    a = service.compile(request(), actor="one")
    b = service.compile(request().model_copy(update={"maximum_signal_age_days": 7}), actor="one")
    assert a.compiled_id != b.compiled_id
    service.release_compilation(a.compiled_id, actor="one")
    assert not evicted
    service.release_compilation(b.compiled_id, actor="one")
    assert evicted and len(evicted) == len(set(evicted))


@pytest.mark.parametrize("missing_day", [None, date(2007, 1, 5)])
def test_benchmark_subject_coverage_is_checked_before_submission(service, monkeypatch, missing_day):
    original = service.pools.load_dataset

    def load(pool, *, role, **kwargs):
        frame = original(pool, role=role, **kwargs)
        if role == "benchmark_market":
            frame = frame.loc[frame.session_date.dt.date >= date(2007, 1, 3)].copy()
            if missing_day:
                frame = frame.loc[frame.session_date.dt.date != missing_day]
        return frame

    monkeypatch.setattr(service.pools, "load_dataset", load)
    automatic = request().model_copy(update={"start": None, "end": None})
    if missing_day:
        with pytest.raises(ValueError, match="framework_benchmark_price_gap:2007-01-05"):
            service.window(automatic)
    else:
        assert service.window(automatic).start == date(2007, 1, 3)
        assert service.window(automatic).history_start < date(2007, 1, 3)
        with pytest.raises(ValueError, match="framework_window_outside_ready_coverage:2007-01-03"):
            service.compile(request(), actor="one")


def test_automatic_window_tracks_publications_and_keeps_submitted_evidence(service):
    from dataclasses import replace

    automatic = request().model_copy(update={"start": None, "end": None})
    before = service.window(automatic)
    full = service.pools.pool
    # A shorter admitted release limits the default, even if files contain later bars.
    service.pools.pool = replace(full, coverage_end=before.end.replace(day=before.end.day - 1))
    earlier = service.window(automatic)
    assert earlier.end < before.end
    compiled = service.compile(automatic, actor="auto")
    service.pools.pool = replace(full, asset_pool_revision_id=uuid4())
    with pytest.raises(Exception, match="automatic_window_inputs_changed_recompile"):
        service.submit(
            FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="auto"
        )
    assert service.window(automatic).end == before.end
    assert service.window(automatic).start == before.start


def test_manual_window_retains_explicit_dates(service):
    window = service.window(request())
    assert window.start == request().start
    assert window.end == request().end


def test_automatic_submission_checks_unified_inputs_even_when_legacy_pool_is_unchanged(
    service, monkeypatch
):
    from dataclasses import replace
    from types import SimpleNamespace

    from style_rotation.experiment.run_context import RunContextError

    automatic = request().model_copy(update={"start": None, "end": None})
    compiled = service.compile(automatic, actor="freshness")
    plan = service.plans[compiled.compiled_id]
    # Simulate a compiled unified context; rejection must precede task creation.
    plan.resolved = replace(
        plan.resolved, investment=SimpleNamespace(unified_valuation=("pinned",))
    )

    def changed(context):
        raise RunContextError("run_context_unified_inputs_changed_recompile")

    monkeypatch.setattr(service.contexts, "require_current_unified_inputs", changed)
    with pytest.raises(RunContextError, match="unified_inputs_changed_recompile"):
        service.submit(
            FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()),
            actor="freshness",
        )
    assert not service.task_plans


def test_already_submitted_task_is_not_rebound_by_freshness_validation(service, monkeypatch):
    automatic = request().model_copy(update={"start": None, "end": None})
    compiled = service.compile(automatic, actor="frozen")
    submission = FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4())
    original = service.submit(submission, actor="frozen")

    def forbidden(context):
        raise AssertionError("idempotent submission must keep original inputs")

    monkeypatch.setattr(service.contexts, "require_current_unified_inputs", forbidden)
    assert service.submit(submission, actor="frozen").task_id == original.task_id
    service.lane.submit(lambda: None).result(timeout=20)


def test_detail_uses_light_provenance_without_expanding_context(service, monkeypatch):
    from style_rotation.experiment.run_context import ResolvedRunContext

    compiled = service.compile(request(), actor="one")
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()), actor="one"
    )
    service.lane.submit(lambda: None).result(timeout=20)
    result = service.result(task.task_id, actor="one")

    def forbidden(*args, **kwargs):
        pytest.fail("detail expanded complete context evidence")

    monkeypatch.setattr(ResolvedRunContext, "evidence_document", forbidden)
    detail = service.detail(task.task_id, result.paths[0].result_id, actor="one")
    assert detail.provenance["full_evidence_available"]
    assert "investment_context" not in detail.provenance
