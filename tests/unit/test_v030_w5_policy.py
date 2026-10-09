from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from style_rotation.runtime.local_pipeline import LocalPipeline
from style_rotation.runtime.task_policy import CURRENT_GUARD, failure_state, require_current


@pytest.mark.parametrize(
    "kind,error,expected",
    [
        ("backtest", ValueError("invalid_model_configuration"), "blocked"),
        ("recommend", ValueError("task_inputs_superseded"), "superseded"),
        ("backtest", ValueError("backtest_inputs_changed_requeue"), "superseded"),
        ("recommend", ValueError("recommendation_waiting_for_latest_due_data"), "retry"),
        ("recommend", ValueError("asset_history_not_ready"), "retry"),
        ("backtest", TimeoutError("source timeout"), "retry"),
        ("refresh", ValueError("quality_gate"), "retry"),
    ],
)
def test_failure_policy(kind, error, expected):
    assert failure_state(kind, error) == expected


def test_guard_is_scoped_and_prevents_obsolete_work():
    token = CURRENT_GUARD.set(lambda: False)
    try:
        with pytest.raises(ValueError, match="superseded"):
            require_current()
    finally:
        CURRENT_GUARD.reset(token)
    require_current()


def test_repeated_fast_exits_increase_hidden_worker_backoff(tmp_path, monkeypatch):
    owner = LocalPipeline(tmp_path, tmp_path)
    owner.log = BytesIO()
    owner.process = Mock(poll=Mock(return_value=1))
    waits = []

    def wait(seconds):
        waits.append(seconds)
        return len(waits) > 6

    owner.stopped = SimpleNamespace(wait=wait)

    def spawn():
        owner.process = Mock(poll=Mock(return_value=1))

    monkeypatch.setattr(owner, "_spawn", spawn)
    owner._supervise()
    assert waits[:6] == [5, 30, 5, 60, 5, 120]


def test_lane_queue_is_measured_separately_and_obsolete_prepare_never_runs(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from style_rotation.runtime import task_policy
    from style_rotation.runtime.task_policy import TASK_TIMINGS, submit_measured

    ticks = iter((10.0, 10.25))
    monkeypatch.setattr(task_policy, "time", SimpleNamespace(perf_counter=lambda: next(ticks)))
    timing = {"compute_lane_queue_seconds": 0.0}
    release = Event()
    token = TASK_TIMINGS.set(timing)
    guard_token = CURRENT_GUARD.set(lambda: False)
    called = []
    try:
        with ThreadPoolExecutor(max_workers=1) as lane:
            lane.submit(release.wait)
            future = submit_measured(lane, lambda: called.append(True))
            release.set()
            with pytest.raises(ValueError, match="superseded"):
                future.result(timeout=5)
        assert not called and timing["compute_lane_queue_seconds"] == 0.25
    finally:
        release.set()
        CURRENT_GUARD.reset(guard_token)
        TASK_TIMINGS.reset(token)
