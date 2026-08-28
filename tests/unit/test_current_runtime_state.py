from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.runtime.current_state import ConfiguredCurrentRuntimeState


class _Reader:
    def database_revision(self) -> str:
        return "current-test-revision"


def test_current_runtime_is_active_without_historical_release_evidence() -> None:
    client = TestClient(
        create_app(
            _Reader(),  # type: ignore[arg-type]
            current_runtime_state=ConfiguredCurrentRuntimeState(),
        )
    )

    response = client.get("/api/v2/runtime-status")

    assert response.status_code == 200
    assert response.json() == {
        "context": {
            "api_version": "v2",
            "system_version": "0.23.0",
            "read_only": False,
        },
        "quality": {"state": "ok", "codes": []},
        "mode": "active",
        "research_editing_allowed": True,
        "product_operations_allowed": True,
        "maintenance_read_only": False,
        "workspace_compatibility_epoch": "v0.23-current-runtime-1",
        "reason_codes": [],
    }
    assert client.get("/api/v2/health").json()["context"]["read_only"] is False


def test_current_maintenance_mode_is_explicit_and_fail_closed() -> None:
    client = TestClient(
        create_app(
            _Reader(),  # type: ignore[arg-type]
            current_runtime_state=ConfiguredCurrentRuntimeState(
                maintenance_read_only=True
            ),
        )
    )

    response = client.get("/api/v2/runtime-status")

    assert response.status_code == 200
    payload = response.json()
    assert payload["mode"] == "maintenance_read_only"
    assert payload["research_editing_allowed"] is False
    assert payload["product_operations_allowed"] is False
    assert payload["reason_codes"] == ["current_runtime_maintenance_read_only"]
    assert client.get("/api/v2/health").json()["context"]["read_only"] is True
