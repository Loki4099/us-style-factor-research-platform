from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.v022.suite_worker_readiness import LocalSuiteWorkerHeartbeat


class _Reader:
    def database_revision(self) -> None:
        return None


def test_local_suite_worker_heartbeat_reports_ready_stopped_and_stale(tmp_path) -> None:
    heartbeat = LocalSuiteWorkerHeartbeat(tmp_path / "suite-worker.json")
    assert heartbeat.read().state == "unavailable"

    heartbeat.write(worker_key="worker-a", state="ready")
    ready = heartbeat.read()
    assert ready.ready is True
    assert ready.state == "ready"
    assert ready.worker_key == "worker-a"

    heartbeat.write(worker_key="worker-a", state="stopped")
    assert heartbeat.read().state == "stopped"

    document = json.loads(heartbeat.path.read_text(encoding="utf-8"))
    document["state"] = "working"
    document["heartbeat_at"] = (datetime.now(UTC) - timedelta(seconds=30)).isoformat()
    heartbeat.path.write_text(json.dumps(document), encoding="utf-8")
    stale = heartbeat.read(max_age_seconds=10)
    assert stale.ready is False
    assert stale.state == "stale"


def test_local_suite_worker_heartbeat_fails_closed_on_malformed_document(tmp_path) -> None:
    heartbeat = LocalSuiteWorkerHeartbeat(tmp_path / "suite-worker.json")
    heartbeat.path.write_text("not-json", encoding="utf-8")
    assert heartbeat.read().state == "error"


def test_runtime_readiness_api_uses_the_injected_heartbeat(tmp_path) -> None:
    heartbeat = LocalSuiteWorkerHeartbeat(tmp_path / "suite-worker.json")
    heartbeat.write(worker_key="worker-api", state="working")
    client = TestClient(
        create_app(  # type: ignore[arg-type]
            _Reader(),
            suite_worker_heartbeat=heartbeat,
        )
    )

    response = client.get("/api/v2/workspace/graph-suite-runtime/readiness")

    assert response.status_code == 200
    assert response.json()["ready"] is True
    assert response.json()["state"] == "working"
    assert response.json()["worker_key"] == "worker-api"
