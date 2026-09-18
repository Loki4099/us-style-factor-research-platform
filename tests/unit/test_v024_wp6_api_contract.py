from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import cast

from fastapi.testclient import TestClient
from httpx import Response

from style_rotation.api.actor_context import AuthenticatedActor
from style_rotation.api.app import create_app
from style_rotation.data.asset_pool import AssetRuntimeScope
from style_rotation.product.management import ProductSummary
from style_rotation.product.runtime import ProductRecommendationRunResult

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


class _FullActor:
    def current(self) -> AuthenticatedActor:
        return AuthenticatedActor(
            actor_key="server-owner",
            roles=frozenset({"researcher", "operator"}),
            authentication_source="test-server-context",
        )


class _ProductManagement:
    def list(self) -> tuple[ProductSummary, ...]:
        return (
            ProductSummary(
                product_definition_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
                product_key="weekly_etf",
                display_name="Weekly ETF",
                description="Durable Product",
                lifecycle_state="active",
                deployment_generation=2,
                active_product_version_id=uuid.UUID("22222222-2222-4222-8222-222222222222"),
                latest_version_number=1,
                decision_schedule_key="weekly",
                production_activation_channel="production_us_etf_exact20",
                recommendation_state="current",
                recommendation_decision_session=date(2026, 9, 4),
                recommendation_effective_session=date(2026, 9, 8),
                warning_codes=("historical_membership_retrospective",),
                created_at=datetime(2026, 9, 1, tzinfo=UTC),
                updated_at=datetime(2026, 9, 4, tzinfo=UTC),
            ),
        )


class _ProductRecommendations:
    def run_due(self, product_key: str) -> ProductRecommendationRunResult:
        assert product_key == "weekly_etf"
        return ProductRecommendationRunResult(
            product_key=product_key,
            product_version_id=uuid.UUID("22222222-2222-4222-8222-222222222222"),
            product_run_id=uuid.UUID("33333333-3333-4333-8333-333333333333"),
            decision_session=date(2026, 9, 4),
            status="completed",
            product_recommendation_id=uuid.UUID("44444444-4444-4444-8444-444444444444"),
            reused=True,
            warning_codes=("historical_membership_retrospective",),
        )


class _ResearchPool:
    def __init__(
        self,
        activation_channel: str,
        *,
        universe_key: str,
        market_key: str,
        instrument_family: str,
        currency: str,
        calendar_keys: tuple[str, ...],
    ) -> None:
        self.asset_pool_revision_id = uuid.uuid5(uuid.NAMESPACE_URL, activation_channel)
        self.activation_channel = activation_channel
        self.release_fingerprint = "a" * 64
        self.universe_key = universe_key
        self._scope = AssetRuntimeScope(
            universe_key=universe_key,
            market_keys=(market_key,),
            instrument_families=(instrument_family,),
            currencies=(currency,),
            calendar_keys=calendar_keys,
        )

    def runtime_scope(self) -> AssetRuntimeScope:
        return self._scope


class _AssetPools:
    def __init__(self) -> None:
        self._pools = {
            item.activation_channel: item
            for item in (
                _ResearchPool(
                    "research_us_stock_sp500_historical",
                    universe_key="sp500_historical_free_research",
                    market_key="US",
                    instrument_family="stock",
                    currency="USD",
                    calendar_keys=("XNYS",),
                ),
                _ResearchPool(
                    "research_us_etf_exact20",
                    universe_key="us_etf_exact20_research",
                    market_key="US",
                    instrument_family="etf",
                    currency="USD",
                    calendar_keys=("XNYS",),
                ),
                _ResearchPool(
                    "research_cn_etf_style9_plus_star1",
                    universe_key="cn_etf_style9_plus_star1",
                    market_key="CN",
                    instrument_family="etf",
                    currency="CNY",
                    calendar_keys=("XSHG", "XSHE"),
                ),
            )
        }

    def resolve(self, *, profile: str, activation_channel: str) -> _ResearchPool:
        assert profile == "research_backtest"
        try:
            return self._pools[activation_channel]
        except KeyError as error:
            raise LookupError(activation_channel) from error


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
    app = create_app(_Reader(), asset_pools=_AssetPools())  # type: ignore[arg-type]
    with TestClient(app) as client:
        response = client.get(
            "/api/v2/current/research-methods",
            params={"activation_channel": "research_us_stock_sp500_historical"},
        )

    assert response.status_code == 200
    assert len(response.content) < 5_000
    methods = response.json()["methods"]
    scope = response.json()["scope"]
    assert scope["market_execution_environment_key"] == "us_sp500_stock_v1"
    assert scope["instrument_family"] == "stock"
    assert set(methods) == {
        "contract_version",
        "models",
        "strategies",
        "strategy_presets",
        "defenses",
        "timing_methods",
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
    assert [item["variant_key"] for item in methods["strategies"]] == [
        "cross_section_rank_top_k_large_cap"
    ]
    assert [item["variant_key"] for item in methods["defenses"]] == [
        "rsp_spy63_relative_strength_defense"
    ]


def test_research_methods_are_filtered_by_resolved_asset_identity() -> None:
    app = create_app(_Reader(), asset_pools=_AssetPools())  # type: ignore[arg-type]
    with TestClient(app) as client:
        us_etf = client.get(
            "/api/v2/current/research-methods",
            params={"activation_channel": "research_us_etf_exact20"},
        )
        cn_etf = client.get(
            "/api/v2/current/research-methods",
            params={"activation_channel": "research_cn_etf_style9_plus_star1"},
        )
        unscoped = client.get("/api/v2/current/research-methods")

    assert us_etf.status_code == 200
    assert us_etf.json()["scope"]["market_execution_environment_key"] == "us_etf_v1"
    assert us_etf.json()["methods"]["defenses"] == []
    assert [item["variant_key"] for item in us_etf.json()["methods"]["strategies"]] == [
        "cross_section_rank_top_k_etf"
    ]
    assert cn_etf.status_code == 200
    assert cn_etf.json()["scope"]["market_execution_environment_key"] == (
        "cn_domestic_equity_etf_v1"
    )
    assert cn_etf.json()["methods"]["defenses"] == []
    assert unscoped.status_code == 422


def test_openapi_is_current_and_is_the_only_frontend_server_type_source() -> None:
    runtime_contract = create_app(_Reader()).openapi()
    generated_contract = json.loads(OPENAPI.read_text(encoding="utf-8"))
    schemas = generated_contract["components"]["schemas"]
    method_property = schemas["CurrentResearchMethodCatalogResponse"]["properties"]["methods"]
    client_source = CLIENT.read_text(encoding="utf-8")

    assert generated_contract == runtime_contract
    assert "/api/v2/current/product-timing" in generated_contract["paths"]
    assert "/api/v2/current/framework/tasks" in generated_contract["paths"]
    assert not (OPENAPI.parent / "timing.openapi.generated.json").exists()
    assert not (OPENAPI.parent / "timing.schema.generated.ts").exists()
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


def test_experiment_mutations_use_only_the_server_owned_actor(frozen_v024_runtime) -> None:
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
    with TestClient(create_app(_Reader(), actor_context=_OperatorOnlyActor())) as denied_client:
        denied = denied_client.get(f"/api/v2/current/experiment-tasks/{uuid.uuid4()}")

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


def test_product_promotion_boundary_is_explicitly_available() -> None:
    app = create_app(_Reader())
    with TestClient(app) as client:
        runtime = client.get("/api/v2/runtime-status").json()
        capabilities = client.get("/api/v2/capabilities").json()

    product = next(item for item in capabilities["domains"] if item["key"] == "product")
    app_source = (ROOT / "src" / "style_rotation" / "api" / "app.py").read_text(encoding="utf-8")
    assert runtime["product_operations_allowed"] is True
    assert product["availability"] == "available"
    assert product["delivery_milestone"] == "P4"
    assert "outside WP3" not in app_source


def test_product_catalog_and_manual_recommendation_use_current_typed_api() -> None:
    app = create_app(
        _Reader(),
        actor_context=_FullActor(),
        product_management=_ProductManagement(),  # type: ignore[arg-type]
        product_recommendations=_ProductRecommendations(),
    )
    with TestClient(app) as client:
        catalog = client.get("/api/v2/current/products")
        run = client.post("/api/v2/current/products/weekly_etf/run")

    assert catalog.status_code == 200
    assert catalog.json()["items"][0]["product_key"] == "weekly_etf"
    assert catalog.json()["items"][0]["recommendation_state"] == "current"
    assert catalog.json()["quality"] == {
        "state": "warning",
        "codes": ["historical_membership_retrospective"],
    }
    assert run.status_code == 200
    assert run.json()["status"] == "completed"
    assert run.json()["reused"] is True
    assert run.json()["product_recommendation_id"] == ("44444444-4444-4444-8444-444444444444")


def test_production_refresh_failure_returns_public_retryable_error() -> None:
    from style_rotation.data.refresh.production_current import ProductionCurrentRefreshError

    class FailingRecommendations:
        def run_due(self, product_key: str) -> ProductRecommendationRunResult:
            raise ProductionCurrentRefreshError("production_refresh_process_failed")

    app = create_app(
        _Reader(), actor_context=_FullActor(),
        product_recommendations=FailingRecommendations(),
    )
    with TestClient(app) as client:
        response = client.post("/api/v2/current/products/weekly_etf/run")
    assert response.status_code == 503
    assert response.json()["code"] == "production_refresh_process_failed"
    assert "Traceback" not in response.text
