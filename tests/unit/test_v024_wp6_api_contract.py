from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import cast

from fastapi.testclient import TestClient
from httpx import Response

from style_rotation.api.actor_context import AuthenticatedActor
from style_rotation.api.app import create_app

ROOT = Path(__file__).resolve().parents[2]
OPENAPI = ROOT / "frontend" / "src" / "api" / "openapi.generated.json"
CLIENT = ROOT / "frontend" / "src" / "api" / "client.ts"
REQUEST_ID = re.compile(r"^[0-9a-f]{32}$")


class _Reader:
    def database_revision(self) -> str:
        return "v024-wp6-api"


class _ExplodingReader:
    def database_revision(self) -> str:
        raise RuntimeError("private_database_exception:password=never-publish")


class _OperatorOnlyActor:
    def current(self) -> AuthenticatedActor:
        return AuthenticatedActor(
            actor_key="server-operator",
            roles=frozenset({"operator"}),
            authentication_source="test-server-context",
        )


def _assert_correlated_error(
    response: Response,
    *,
    status_code: int,
    code: str,
) -> dict[str, object]:
    assert response.status_code == status_code
    payload = cast(dict[str, object], response.json())
    assert payload["code"] == code
    correlation_id = payload["request_id"]
    assert isinstance(correlation_id, str)
    assert REQUEST_ID.fullmatch(correlation_id)
    assert response.headers["X-Request-ID"] == correlation_id
    assert set(payload) == {"code", "message", "request_id", "details"}
    return payload


def test_research_methods_publish_a_minimal_strongly_typed_view() -> None:
    app = create_app(_Reader())
    with TestClient(app) as client:
        response = client.get("/api/v2/current/research-methods")

    assert response.status_code == 200
    assert len(response.content) < 5_000
    methods = response.json()["methods"]
    assert set(methods) == {
        "contract_version",
        "models",
        "strategies",
        "strategy_presets",
        "defenses",
    }
    assert methods["models"]
    assert methods["strategies"]
    assert methods["strategy_presets"]
    assert set(methods["models"][0]) == {
        "family_key",
        "name",
        "execution_mode",
        "minimum_inputs",
        "maximum_inputs",
        "parameter_preset_keys",
        "target_keys",
        "training_preset_keys",
    }


def test_openapi_is_current_and_is_the_only_frontend_server_type_source() -> None:
    runtime_contract = create_app(_Reader()).openapi()
    generated_contract = json.loads(OPENAPI.read_text(encoding="utf-8"))
    schemas = generated_contract["components"]["schemas"]
    method_property = schemas["CurrentResearchMethodCatalogResponse"]["properties"][
        "methods"
    ]
    client_source = CLIENT.read_text(encoding="utf-8")

    assert generated_contract == runtime_contract
    assert method_property == {"$ref": "#/components/schemas/CurrentResearchMethods"}
    assert schemas["ApiError"]["required"] == ["code", "message", "request_id"]
    assert "researcher_id" not in json.dumps(generated_contract)
    assert "interface Research" not in client_source
    assert "authenticatedActorKey" not in client_source
    assert 'components["schemas"]["CurrentResearchMethods"]' in client_source
    health_errors = generated_contract["paths"]["/api/v2/health"]["get"]["responses"]
    for status in ("400", "403", "404", "409", "422", "423", "500", "503"):
        assert health_errors[status]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ApiError"
        }


def test_experiment_mutations_use_only_the_server_owned_actor() -> None:
    app = create_app(_Reader())
    with TestClient(app) as client:
        forged = client.post(
            "/api/v2/current/experiment-tasks",
            json={
                "researcher_id": "spoofed-client-actor",
                "compiled_experiment_id": str(uuid.uuid4()),
                "idempotency_key": str(uuid.uuid4()),
            },
        )
        server_owned = client.post(
            "/api/v2/current/experiment-tasks",
            json={
                "compiled_experiment_id": str(uuid.uuid4()),
                "idempotency_key": str(uuid.uuid4()),
            },
        )

    forged_payload = _assert_correlated_error(
        forged,
        status_code=422,
        code="invalid_request",
    )
    assert "spoofed-client-actor" not in json.dumps(forged_payload)
    _assert_correlated_error(
        server_owned,
        status_code=503,
        code="experiment_task_runtime_unavailable",
    )


def test_public_errors_are_stable_sanitized_and_correlated() -> None:
    with TestClient(
        create_app(_ExplodingReader()),
        raise_server_exceptions=False,
    ) as internal_client:
        internal = internal_client.get("/api/v2/health")
    with TestClient(create_app(_Reader())) as client:
        missing = client.get("/api/v2/current/factor-library/not-a-factor")
    with TestClient(
        create_app(_Reader(), actor_context=_OperatorOnlyActor())
    ) as denied_client:
        denied = denied_client.get(
            f"/api/v2/current/experiment-tasks/{uuid.uuid4()}"
        )

    internal_payload = _assert_correlated_error(
        internal,
        status_code=500,
        code="internal_error",
    )
    assert "password" not in json.dumps(internal_payload)
    _assert_correlated_error(missing, status_code=404, code="not_found")
    denied_payload = _assert_correlated_error(
        denied,
        status_code=403,
        code="actor_role_denied",
    )
    assert denied_payload["details"] == {"required_role": "researcher"}


def test_static_shell_and_missing_resources_have_explicit_boundaries(
    tmp_path: Path,
) -> None:
    static = tmp_path / "dist"
    assets = static / "assets"
    assets.mkdir(parents=True)
    (static / "index.html").write_text("<html>v0.24</html>", encoding="utf-8")
    (assets / "app.js").write_text("export {};", encoding="utf-8")
    app = create_app(_Reader(), static_directory=static)

    with TestClient(app) as client:
        root = client.get("/")
        nested = client.get("/experiments")
        asset = client.get("/assets/app.js")
        missing_asset = client.get("/assets/missing.js")
        favicon = client.get("/favicon.ico")
        unknown_api = client.get("/api/v2/not-a-route")

    assert root.status_code == 200
    assert nested.status_code == 200
    assert asset.status_code == 200
    _assert_correlated_error(
        missing_asset,
        status_code=404,
        code="static_resource_not_found",
    )
    _assert_correlated_error(
        favicon,
        status_code=404,
        code="static_resource_not_found",
    )
    _assert_correlated_error(
        unknown_api,
        status_code=404,
        code="api_route_not_found",
    )


def test_product_boundary_is_explicitly_unavailable_without_stale_milestones() -> None:
    app = create_app(_Reader())
    with TestClient(app) as client:
        runtime = client.get("/api/v2/runtime-status").json()
        capabilities = client.get("/api/v2/capabilities").json()

    product = next(item for item in capabilities["domains"] if item["key"] == "product")
    app_source = (ROOT / "src" / "style_rotation" / "api" / "app.py").read_text(
        encoding="utf-8"
    )
    frontend_source = (ROOT / "frontend" / "src" / "App.tsx").read_text(
        encoding="utf-8"
    )
    assert runtime["product_operations_allowed"] is False
    assert product["availability"] == "planned"
    assert product["delivery_milestone"] == "not_scheduled"
    assert "outside WP3" not in app_source
    assert "Post-WP4" not in frontend_source
    assert "Unavailable in v0.24" in frontend_source
