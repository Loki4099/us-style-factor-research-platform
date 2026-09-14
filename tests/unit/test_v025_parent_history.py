from __future__ import annotations

from datetime import date
from threading import RLock
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import (
    JSON,
    Column,
    Date,
    DateTime,
    MetaData,
    Table,
    UniqueConstraint,
    create_engine,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from style_rotation.experiment.compilation import ExperimentCompilationError, ExperimentCompiler
from style_rotation.experiment.schedule import DecisionScheduleService
from style_rotation.product import runtime
from style_rotation.product.rotation_scheduler import RotationParentCoordinator
from style_rotation.product.runtime import (
    ProductRecommendationError,
    ProductRecommendationService,
    _ExecutedTarget,
    _ProductBinding,
)
from style_rotation.product.timing import TimingProductError
from style_rotation.strategy.runtime import StrategyRuntime
from tests.unit.test_v024_product_runtime import _configuration
from tests.unit.test_v024_strategy_experiment_runtime import _fixture, _strategy_request
from tests.unit.test_v025_rotation_promotion import _SQLiteDate, _SQLiteTimestamp, _SQLiteUUID
from tests.unit.test_v025_timing_service import _service_fixture


def _target():
    inputs, model = _fixture()
    schedule = DecisionScheduleService().build(inputs, schedule_key="weekly")
    strategy = StrategyRuntime().build_targets(
        inputs.context, model, schedule, _strategy_request("weekly")
    )
    return _ExecutedTarget(model, strategy, schedule, None, uuid4(), uuid4(), (), "a" * 64)


@pytest.fixture
def published(tmp_path, monkeypatch):
    metadata = MetaData()
    for name in ("_HEAD", "_RUN", "_RECOMMENDATION", "_MEMBER", "_MODEL_STATE"):
        original = getattr(runtime, name)
        columns = []
        for column in original.columns:
            dtype = column.type
            if isinstance(dtype, JSONB):
                dtype = JSON()
            elif isinstance(dtype, UUID):
                dtype = _SQLiteUUID()
            elif isinstance(dtype, DateTime):
                dtype = _SQLiteTimestamp()
            elif isinstance(dtype, Date):
                dtype = _SQLiteDate()
            columns.append(
                Column(
                    column.name,
                    dtype,
                    primary_key=column.primary_key,
                    nullable=column.nullable,
                    server_default=(
                        text(
                            str(column.server_default.arg)
                            .replace("::jsonb", "")
                            .replace("now()", "CURRENT_TIMESTAMP")
                        )
                        if column.server_default is not None
                        else None
                    ),
                )
            )
        constraints = [
            UniqueConstraint(*(column.name for column in item.columns))
            for item in original.constraints
            if isinstance(item, UniqueConstraint)
        ]
        monkeypatch.setattr(runtime, name, Table(original.name, metadata, *columns, *constraints))
    engine = create_engine(f"sqlite:///{tmp_path / 'history.db'}")
    metadata.create_all(engine)
    service = object.__new__(ProductRecommendationService)
    service._engine = engine
    service._product_root = tmp_path
    service._lock = RLock()
    binding = _ProductBinding("parent", uuid4(), "b" * 64, {}, ())
    yield service, binding, engine
    engine.dispose()


def test_historical_publication_selects_its_own_scores_and_never_regresses_head(published):
    service, binding, engine = published
    target = _target()
    dates = tuple(item.decision_session for item in target.schedule.decisions)
    latest_run, _ = service._start_run(
        binding, decision_session=dates[-1], asset_pool_revision_id=target.asset_pool_revision_id
    )
    latest = service._publish(binding, product_run_id=latest_run, target=target)
    older_run, _ = service._start_run(
        binding, decision_session=dates[0], asset_pool_revision_id=target.asset_pool_revision_id
    )
    older = service._publish(
        binding, product_run_id=older_run, target=target, decision_session=dates[0]
    )
    with engine.connect() as connection:
        head = connection.execute(select(runtime._HEAD)).mappings().one()
        assert head["product_recommendation_id"] == latest and head["generation"] == 1
        row = (
            connection.execute(
                select(runtime._RECOMMENDATION).where(
                    runtime._RECOMMENDATION.c.product_recommendation_id == older
                )
            )
            .mappings()
            .one()
        )
        assert row["decision_session"] == dates[0]
        assert row["effective_session"] == target.schedule.decisions[0].execution_session
        assert row["data_known_at"] <= target.schedule.decisions[0].cutoff_at
        actual = (
            connection.execute(
                select(runtime._MEMBER).where(
                    runtime._MEMBER.c.product_recommendation_id == older,
                    runtime._MEMBER.c.member_role == "risk",
                )
            )
            .mappings()
            .all()
        )
        expected = {
            position.security_sid: position.target_weight
            for position in target.strategy.decisions[0].positions
        }
        assert {
            item["security_sid"]: item["target_weight"] for item in actual if item["selected"]
        } == expected
    assert service._start_run(binding, decision_session=dates[0], asset_pool_revision_id=uuid4())[1]


def test_run_history_stops_at_failure_and_keeps_earlier_success(monkeypatch):
    target = _target()
    dates = tuple(item.decision_session for item in target.schedule.decisions[:3])
    service = object.__new__(ProductRecommendationService)
    service._lock = RLock()
    config = _configuration()
    config["rotation_parent"] = {"fixture": True}
    binding = _ProductBinding("parent", uuid4(), "b" * 64, config, ())
    service._binding = lambda key: binding
    service._production_refresh = None
    plan = object()
    requests = []
    service._compiler = SimpleNamespace(
        build_plan=lambda selection, **kwargs: (requests.append(kwargs) or plan, None)
    )
    service._execute = lambda actual, **kwargs: target
    monkeypatch.setattr(runtime, "_product_due_decision_session", lambda *args, **kwargs: dates[-1])
    started, completed, failed = [], [], []
    service._start_run = lambda binding, **kwargs: (
        started.append(kwargs["decision_session"]) or uuid4(),
        False,
    )

    def publish(binding, **kwargs):
        if kwargs["decision_session"] == dates[1]:
            raise ValueError("injected_failure")
        completed.append(kwargs["decision_session"])
        return uuid4()

    service._publish = publish
    service._fail_run = lambda *args, **kwargs: failed.append(kwargs["failure_code"])
    results = service.run_history(
        "parent", expected_product_version_id=binding.product_version_id, decision_sessions=dates
    )
    assert started == list(dates[:2]) and completed == [dates[0]] and len(failed) == 1
    assert [result.status for result in results] == ["completed", "failed"]
    assert requests[0]["required_start_session"] == dates[0]
    with pytest.raises(ProductRecommendationError, match="ordered_unique"):
        service.run_history(
            "parent",
            expected_product_version_id=binding.product_version_id,
            decision_sessions=tuple(reversed(dates)),
        )


def test_compiler_never_substitutes_a_recent_window_for_missing_history():
    compiler = object.__new__(ExperimentCompiler)
    recent = SimpleNamespace(
        window=SimpleNamespace(first_decision_session=date(2024, 3, 1)),
        is_default=True,
        choice_id="recent",
    )
    old = SimpleNamespace(
        window=SimpleNamespace(first_decision_session=date(2024, 1, 1)),
        is_default=False,
        choice_id="old",
    )
    compiler._window_choices = lambda _: (recent, old)
    assert (
        compiler._select_window_choice(
            SimpleNamespace(pool=SimpleNamespace(profile="research_backtest")),
            window_choice_id=None,
            required_start_session=date(2024, 2, 1),
        )
        is old
    )
    with pytest.raises(ExperimentCompilationError, match="unavailable"):
        compiler._select_window_choice(
            SimpleNamespace(pool=SimpleNamespace(profile="research_backtest")),
            window_choice_id=None,
            required_start_session=date(2020, 1, 1),
        )


def test_coordinator_recovers_only_missing_due_parents_after_last_timing_head(tmp_path):
    service, store, _, calendar, binding, source, _ = _service_fixture(tmp_path)
    service.run_due(binding.product_key)
    calls = []

    def run_history(key, *, expected_product_version_id, decision_sessions):
        calls.append(decision_sessions)
        return tuple(
            SimpleNamespace(
                decision_session=day,
                status="completed",
                product_key=key,
                product_version_id=expected_product_version_id,
                product_recommendation_id=uuid4(),
            )
            for day in decision_sessions
        )

    coordinator = RotationParentCoordinator(store.engine, SimpleNamespace(run_history=run_history))
    coordinator._active_parent_key = lambda actual: "parent"
    coordinator.recover_missing(binding, calendar, source.batch.parents)
    assert calls == [(calendar[9],)]  # Friday after the last successful daily publication.
    assert store.read(binding.product_version_id).decision_session == calendar[5]
    coordinator._parents.run_history = lambda *args, **kwargs: ()
    with pytest.raises(TimingProductError, match="history_is_incomplete"):
        coordinator.recover_missing(binding, calendar, source.batch.parents)
    assert store.read(binding.product_version_id).decision_session == calendar[5]


def test_publication_schedule_selects_exact_dates_without_mutating_training_schedule():
    target = _target()
    original = target.schedule
    dates = tuple(p.decision_session for p in original.decisions)
    selected = runtime._publication_schedule(original, (dates[-1],))
    assert selected.decisions == (original.decisions[-1],)
    assert len(original.decisions) > 1
    assert selected.schedule_fingerprint != original.schedule_fingerprint
    assert selected == runtime._publication_schedule(original, (dates[-1],))
    with pytest.raises(ProductRecommendationError, match="not_available"):
        runtime._publication_schedule(original, (date(1900, 1, 1),))
