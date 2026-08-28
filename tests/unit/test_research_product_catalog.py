from __future__ import annotations

from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.product.research_catalog import research_product_catalog


class _Reader:
    def database_revision(self) -> None:
        return None


def test_xb06_catalog_exposes_all_research_products_without_performance_gate() -> None:
    catalog = research_product_catalog()

    assert len(catalog.products) == 10
    assert catalog.governance["performance_gate"] == "none"
    assert catalog.governance["scientific_status"] == "research_only"
    assert catalog.governance["live_trading_authorized"] is False
    assert all(item.runtime_state == "research_ready" for item in catalog.products)
    assert all(item.top_k == 20 for item in catalog.products)


def test_xb06_catalog_uses_canonical_missing_factor_and_context_identities() -> None:
    catalog = research_product_catalog()
    referenced = {
        factor_id
        for product in catalog.products
        for factor_id in (*product.factor_ids, *product.context_ids)
    }

    assert "xs.XS003_MOM_12_7" in referenced
    assert "context.RSP_SPY_REL_LOGRET_63" in referenced
    assert "context.SPY_LOG_RV_21" in referenced
    assert "context.MKT_LOG_RV21" not in referenced


def test_xb06_defense_axes_are_independent_and_opt_in() -> None:
    axes = research_product_catalog().defense_axes

    assert axes["default_portfolio_risk"] == "NONE"
    assert axes["default_position_exit"] == "NONE"
    assert axes["portfolio_risk"] == ["NONE", "P00_RSP_SPY63"]
    assert axes["position_exit"] == [
        "NONE",
        "STOP_ATR2",
        "TAKE_ATR3",
        "BOTH_ATR2_ATR3",
    ]


def test_research_product_api_is_database_independent() -> None:
    response = TestClient(create_app(_Reader())).get("/api/v2/current/research-products")  # type: ignore[arg-type]

    assert response.status_code == 200
    payload = response.json()
    assert payload["catalog_key"] == "us.xb06.final-research-products"
    assert len(payload["products"]) == 10
