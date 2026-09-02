from __future__ import annotations

from typing import Any, cast

from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.factor.library_api import (
    FactorClosurePreviewRequest,
    factor_closure_preview,
    factor_definition_detail,
    factor_library_page,
    operator_catalog,
)


def test_factor_library_query_filters_etf_and_excludes_xs() -> None:
    page = factor_library_page(asset_type="etf", limit=200)

    assert page.total_count == 185
    assert len(page.items) == 185
    assert {item.namespace for item in page.items} == {
        "core",
        "qlib_alpha158_no_vwap_v0_9_7",
    }
    assert all("etf" in item.applicable_asset_types for item in page.items)


def test_factor_library_exposes_context_as_a_separate_axis() -> None:
    context = factor_library_page(scope="context", limit=50)

    assert context.total_count == 20
    assert "context.MKT_LOG_RV21" in {item.definition_id for item in context.items}
    assert {item.definition_kind for item in context.items} == {"market_context"}
    assert {item.namespace for item in context.items} == {"context"}


def test_factor_detail_and_closure_expose_real_ast_dependencies() -> None:
    detail = factor_definition_detail("core.total_return.w5")
    closure = factor_closure_preview(
        FactorClosurePreviewRequest(
            asset_type="etf",
            explicit_asset_definition_ids=(detail.definition_id,),
        )
    )

    assert detail.definition_kind == "asset_factor"
    assert detail.raw_expression.op == "Sub"
    assert detail.operators
    assert closure.ordered_asset_definition_ids == (detail.definition_id,)
    assert "SessionRef" in closure.operator_keys
    assert closure.maximum_required_history_sessions == 5
    assert closure.blockers == ()
    assert operator_catalog().total_count == 53


def test_v023_factor_and_pack_http_contracts_are_public_and_ordered() -> None:
    client = TestClient(create_app(cast(Any, object())))

    factors = client.get(
        "/api/v2/current/factor-library",
        params={"asset_type": "etf", "namespace": "core", "limit": 50},
    )
    assert factors.status_code == 200
    assert factors.json()["total_count"] == 28

    packs = client.get(
        "/api/v2/current/feature-packs", params={"asset_type": "etf"}
    )
    assert packs.status_code == 200
    assert "xs_market_11" not in {
        item["pack_key"] for item in packs.json()["packs"]
    }

    compiled = client.post(
        "/api/v2/current/feature-packs/compile-preview",
        json={"asset_type": "etf", "pack_keys": ["etf_research_185"]},
    )
    assert compiled.status_code == 200
    payload = compiled.json()
    assert len(payload["ordered_definition_ids"]) == 185
    assert payload["model_feature_schema"]["maximum_inputs"] == 256

    signal = client.post(
        "/api/v2/current/signal-views/compile-preview",
        json={
            "definition_id": "core.total_return.w5",
            "asset_type": "etf",
            "asset_context_fingerprint": "c" * 64,
            "transforms": [
                {"transform": "cs_rank", "direction": 1},
                {"transform": "signed_view", "direction": -1},
            ],
        },
    )
    assert signal.status_code == 200
    assert signal.json()["expression"]["op"] == "SignedView"


def test_v023_pack_http_contract_rejects_stock_only_pack_for_etf() -> None:
    client = TestClient(create_app(cast(Any, object())))

    response = client.post(
        "/api/v2/current/feature-packs/compile-preview",
        json={"asset_type": "etf", "pack_keys": ["xs_market_11"]},
    )

    assert response.status_code == 422
    assert "incompatible with etf" in response.json()["message"]

    explicit = client.post(
        "/api/v2/current/feature-packs/compile-preview",
        json={
            "asset_type": "etf",
            "explicit_definition_ids": ["xs.XS001_MOM_255_0"],
        },
    )
    assert explicit.status_code == 422
    assert "incompatible with etf" in explicit.json()["message"]


def test_v023_pack_http_contract_requires_and_exposes_context_broadcast() -> None:
    client = TestClient(create_app(cast(Any, object())))
    request = {
        "asset_type": "stock",
        "pack_keys": ["core_technical_28", "market_context_20"],
    }

    rejected = client.post(
        "/api/v2/current/feature-packs/compile-preview", json=request
    )
    accepted = client.post(
        "/api/v2/current/feature-packs/compile-preview",
        json={**request, "broadcast_context": True},
    )

    assert rejected.status_code == 422
    assert "BroadcastContextToAssetPanel" in rejected.json()["message"]
    assert accepted.status_code == 200
    payload = accepted.json()
    assert payload["context_broadcast_policy"]["cross_session_fill"] is False
    assert len(payload["model_feature_schema"]["context_broadcast_definition_ids"]) == 20


def test_factor_search_aliases_find_current_core_and_context_inputs() -> None:
    assert factor_library_page(
        asset_type="stock", search="12-7mom", limit=50
    ).items[0].definition_id == "xs.XS003_MOM_12_7"
    assert factor_library_page(
        scope="context", search="RSP/SPY", limit=50
    ).items[0].definition_id == "context.RSP_SPY_REL_LOGRET_63"
    assert factor_library_page(
        scope="context", search="MKT_LOG_RV21", limit=50
    ).items[0].definition_id == "context.MKT_LOG_RV21"
