import hashlib
import json
from pathlib import Path

import pytest

from style_rotation.config import current_release as module

ROOT = Path(__file__).resolve().parents[2]


def test_formal_application_retires_included_timing_router_writes():
    from fastapi.testclient import TestClient

    from style_rotation.api.app import create_app

    class Reader:
        def database_revision(self):
            return "test-no-database"

    with TestClient(create_app(Reader())) as client:
        paths = client.get("/api/v2/openapi.json").json()["paths"]
        assert "/api/v2/current/products/{product_key}/timing/run" not in paths
        assert "/api/v2/current/products/{product_key}/timing" in paths
        assert client.post("/api/v2/current/products/test/timing/run").status_code == 410


@pytest.fixture
def activation(monkeypatch, tmp_path):
    document = json.loads((ROOT / "src/style_rotation/config/current_release.json").read_bytes())
    document.update(
        release_key="MigratoryBird-v0.25",
        system_version="0.25.0",
        display_version="v0.25",
        workspace_epoch="MigratoryBird-v0.25",
        database_transition="v025_verified_database_active",
        contract_release={
            "manifest_path": "v0.25/contract_release.v0.25.0.json",
            "manifest_sha256": hashlib.sha256(
                (ROOT / "v0.25/contract_release.v0.25.0.json").read_bytes()
            ).hexdigest(),
        },
    )
    monkeypatch.setattr(module, "files", lambda package: tmp_path)
    module.current_release_manifest.cache_clear()

    def write(value):
        (tmp_path / "current_release.json").write_text(json.dumps(value), encoding="utf-8")
        module.current_release_manifest.cache_clear()

    write(document)
    yield document, write
    module.current_release_manifest.cache_clear()


def test_activation_preserves_verified_contract_bytes(activation):
    document, _ = activation
    manifest = module.validate_current_release_repository(ROOT)
    assert manifest.contract_version == "0.25.0"
    assert manifest.governance.freeze_status == "candidate_not_active"
    assert (
        module.current_release_manifest().contract_release.manifest_sha256
        == document["contract_release"]["manifest_sha256"]
    )


def test_v026_activation_uses_its_verified_catalog_release(activation):
    document, write = activation
    path = "v0.26/contracts/contract_release.v0.26.0.json"
    document.update(
        release_key="MigratoryBird-v0.26",
        system_version="0.26.0",
        display_version="v0.26",
        workspace_epoch="MigratoryBird-v0.26",
        database_transition="v026_verified_database_active",
        contract_release={
            "manifest_path": path,
            "manifest_sha256": hashlib.sha256((ROOT / path).read_bytes()).hexdigest(),
        },
    )
    write(document)
    assert module.validate_current_release_repository(ROOT).contract_version == "0.26.0"
    module.require_current_database_runtime("product_promotion")


@pytest.mark.parametrize(
    "field,value",
    [
        ("workspace_epoch", "MigratoryBird-v0.24"),
        ("system_version", "0.26.0"),
        ("database_transition", "v024_database_baseline_active"),
        (
            "contract_release",
            {"manifest_path": "v0.24/contract_release.v0.24.0.json", "manifest_sha256": "0" * 64},
        ),
        (
            "contract_release",
            {"manifest_path": "v0.25/contract_release.v0.25.0.json", "manifest_sha256": "0" * 64},
        ),
    ],
)
def test_mixed_activation_rejected(activation, field, value):
    document, write = activation
    document[field] = value
    write(document)
    with pytest.raises(ValueError):
        module.validate_current_release_repository(ROOT)


def test_retirement_blocks_old_mutations_before_handlers_and_keeps_reads():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from style_rotation.api.release_routes import retire_legacy_writes

    app = FastAPI()
    calls = []

    @app.post("/api/v2/current/experiment-compilations")
    def old_write():
        calls.append("old")
        return {}

    @app.get("/api/v2/current/experiment-tasks/{task_id}")
    def history(task_id: str):
        return {"task_id": task_id}

    @app.post("/api/v2/current/framework/tasks")
    def new_write():
        return {"accepted": True}

    retire_legacy_writes(app)
    with TestClient(app) as client:
        for path in [
            "/api/v2/current/experiment-compilations",
            "/api/v2/current/experiment-tasks",
            "/api/v2/current/experiment-tasks/x/promote-product",
            "/api/v2/current/products/x/timing/run",
        ]:
            assert client.post(path, json={}).status_code == 410
        assert client.get("/api/v2/current/experiment-tasks/x").status_code == 200
        assert client.post("/api/v2/current/framework/tasks").json() == {"accepted": True}
        assert not calls
        assert (
            "/api/v2/current/experiment-compilations"
            not in client.get("/openapi.json").json()["paths"]
        )
