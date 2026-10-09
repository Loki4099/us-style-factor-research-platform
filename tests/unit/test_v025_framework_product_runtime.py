from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from style_rotation.product.framework_recommendation import run_framework_due
from style_rotation.product.runtime import _ProductBinding
from tests.unit.test_v025_framework_session import request
from tests.unit.test_v025_framework_session import service as service


def runtime(service, monkeypatch):
    monkeypatch.setattr("style_rotation.product.validity.record_invalidations", lambda engine: 0)
    monkeypatch.setattr("style_rotation.product.validity.require_valid_product", lambda *args: None)
    draft = request()
    window, start, end = service._resolve_window(draft)
    resolve = service.resolver.resolve
    monkeypatch.setattr(service, "_resolve_window", lambda d, *, profile: (window, start, end))
    monkeypatch.setattr(
        service.resolver, "resolve", lambda s, *, window, profile: resolve(s, window=window)
    )
    binding = _ProductBinding(
        "fixture",
        uuid4(),
        "a" * 64,
        {
            "framework_selection": draft.selection.model_dump(mode="json"),
            "maximum_signal_age_days": 10,
        },
        (),
    )
    runner = SimpleNamespace(
        _framework_sessions=service,
        _production_refresh=None,
        _start_run=Mock(return_value=(uuid4(), False)),
        _persist_recommendation=Mock(return_value=uuid4()),
        _fail_run=Mock(),
    )
    return runner, binding


def test_framework_publishes_final_observed_day_with_next_session(service, monkeypatch):
    runner, binding = runtime(service, monkeypatch)
    result = run_framework_due(runner, binding)
    assert result.status == "completed", runner._fail_run.call_args
    record = runner._persist_recommendation.call_args.kwargs["recommendation"]
    assert str(record.decision_session) == "2007-01-10"
    assert record.effective_session > record.decision_session
    assert record.data_known_at <= record.decision_cutoff_at
    assert abs(sum(m.target_weight for m in record.members) - 1) < 1e-10
    runner._fail_run.assert_not_called()


def test_framework_failed_preparation_cannot_publish(service, monkeypatch):
    runner, binding = runtime(service, monkeypatch)

    def fail(*args, **kwargs):
        raise ValueError("fixture_signal_failure")

    monkeypatch.setattr(
        "style_rotation.product.framework_recommendation.prepare_framework_execution", fail
    )
    result = run_framework_due(runner, binding)
    assert result.status == "failed"
    runner._persist_recommendation.assert_not_called()
    runner._fail_run.assert_called_once()


def test_framework_recommendation_keeps_unscored_investment_members(service, monkeypatch):
    from tests.unit.test_v025_framework_runtime import fixture

    runner, binding = runtime(service, monkeypatch)
    doc, investment, scores = fixture()
    for branch in doc["branches"]:
        branch["frequencies"] = ["daily"]
    doc["investment"]["selection"] = {"mode": "all_pool", "subject_keys": []}
    doc["branches"][1]["signals"]["sources"][0]["selection"] = {
        "mode": "all_pool",
        "subject_keys": [],
    }
    binding.configuration["framework_selection"] = doc
    absent_sid = str(investment.context.available_security_sids[0])
    frame = scores["cross_sectional"]
    frame.loc[frame.security_sid.eq(absent_sid), "score"] = float("nan")
    frame["missing_reason"] = None
    frame.loc[frame.security_sid.eq(absent_sid), "missing_reason"] = "insufficient_history"
    prepared = SimpleNamespace(
        investment=investment, scores=scores, identity="a" * 64, trained_models={}
    )
    monkeypatch.setattr(
        "style_rotation.product.framework_recommendation.prepare_framework_execution",
        lambda *args, **kwargs: prepared,
    )
    result = run_framework_due(runner, binding)
    assert result.status == "completed", runner._fail_run.call_args
    record = runner._persist_recommendation.call_args.kwargs["recommendation"]
    members = {str(m.security_sid): m for m in record.members if m.member_role == "risk"}
    assert set(members) == {str(s) for s in investment.context.available_security_sids}
    missing = members[absent_sid]
    assert missing.score is None and missing.rank is None
    assert missing.missing_reason == "insufficient_history"
    assert missing.target_weight == 0 and not missing.selected


def test_candidate_input_change_during_preparation_cannot_publish(service, monkeypatch):
    from style_rotation.product import run_revision

    runner, binding = runtime(service, monkeypatch)
    runner._engine = SimpleNamespace(url=SimpleNamespace(database="style_rotation_v030_candidate"))
    snapshots = iter(({"heads": ["old"]}, {"heads": ["new"]}))
    monkeypatch.setattr(run_revision, "candidate_inputs", lambda engine, **kwargs: next(snapshots))
    result = run_framework_due(runner, binding)
    assert result.status == "failed"
    assert result.failure_code == "framework_product_inputs_changed_during_run"
    runner._persist_recommendation.assert_not_called()
    runner._fail_run.assert_called_once()
    assert runner._start_run.call_args.kwargs["input_document"]["catalog"] == {"heads": ["old"]}


def test_candidate_framework_passes_versioned_inputs_to_revision_run(service, monkeypatch):
    from style_rotation.product import run_revision

    runner, binding = runtime(service, monkeypatch)
    runner._engine = SimpleNamespace(url=SimpleNamespace(database="style_rotation_v030_candidate"))
    monkeypatch.setattr(run_revision, "candidate_inputs", lambda engine, **kwargs: {"heads": ["fixed"]})
    result = run_framework_due(runner, binding)
    assert result.status == "completed", runner._fail_run.call_args
    document = runner._start_run.call_args.kwargs["input_document"]
    assert document["catalog"] == {"heads": ["fixed"]}
    assert document["investment_context"]
    assert document["resolved_sources"]
