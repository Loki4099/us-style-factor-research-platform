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
