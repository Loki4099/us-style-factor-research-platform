from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.config.settings import get_settings
from style_rotation.runtime.current_state import ConfiguredCurrentRuntimeState


class _Reader:
    def database_revision(self) -> str:
        return "20260903_001_v024_database_baseline"


def test_current_research_runtime_is_active_while_product_remains_fail_closed() -> None:
    client = TestClient(create_app(_Reader()))  # type: ignore[arg-type]

    response = client.get("/api/v2/runtime-status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "active"
    assert payload["research_editing_allowed"] is True
    assert payload["product_operations_allowed"] is False
    assert payload["maintenance_read_only"] is False
    assert payload["reason_codes"] == ["v0.24_product_runtime_unavailable"]
    assert payload["quality"] == {
        "state": "warning",
        "codes": ["v0.24_product_runtime_unavailable"],
    }
    assert payload["context"]["read_only"] is False


def test_missing_experiment_composition_fails_closed_without_restoring_old_runtime() -> None:
    client = TestClient(create_app(_Reader()))  # type: ignore[arg-type]

    response = client.post(
        "/api/v2/current/experiment-tasks",
        json={
            "researcher_id": get_settings().api_actor_key,
            "compiled_experiment_id": "00000000-0000-4000-8000-000000000000",
            "idempotency_key": "00000000-0000-4000-8000-000000000001",
        },
    )

    assert response.status_code == 503
    assert "v0.24 experiment task runtime is unavailable" in response.json()["message"]


def test_current_maintenance_mode_is_explicit_and_fail_closed() -> None:
    client = TestClient(create_app(
        _Reader(),  # type: ignore[arg-type]
        current_runtime_state=ConfiguredCurrentRuntimeState(maintenance_read_only=True),
    ))

    payload = client.get("/api/v2/runtime-status").json()
    assert payload["mode"] == "maintenance_read_only"
    assert payload["research_editing_allowed"] is False
    assert payload["product_operations_allowed"] is False
    assert payload["reason_codes"] == ["current_runtime_maintenance_read_only"]
    assert client.get("/api/v2/health").json()["context"]["read_only"] is True
