from __future__ import annotations

from typing import Any, cast

from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.factor.library_api import (
    factor_construction_graph,
    factor_definition_detail,
)
from style_rotation.factor.library_catalog import load_factor_registry


class _Reader:
    def database_revision(self) -> str:
        return "v024-wp6-factor-catalog"


def _catalog_ids(
    client: TestClient,
    *,
    asset_type: str,
    scope: str,
    limit: int,
) -> tuple[list[str], int]:
    offset = 0
    collected: list[str] = []
    expected_total: int | None = None
    while expected_total is None or offset < expected_total:
        response = client.get(
            "/api/v2/current/factor-library",
            params={
                "asset_type": asset_type,
                "scope": scope,
                "offset": offset,
                "limit": limit,
            },
        )
        assert response.status_code == 200
        page = cast(dict[str, Any], response.json())
        assert page["offset"] == offset
        assert page["limit"] == limit
        total = cast(int, page["total_count"])
        if expected_total is None:
            expected_total = total
        assert total == expected_total
        items = cast(list[dict[str, Any]], page["items"])
        assert items or offset >= total
        collected.extend(cast(str, item["definition_id"]) for item in items)
        offset += len(items)
    assert expected_total is not None
    return collected, expected_total


def test_factor_catalog_pagination_reaches_every_definition() -> None:
    with TestClient(create_app(_Reader())) as client:
        asset_ids, asset_total = _catalog_ids(
            client,
            asset_type="stock",
            scope="asset",
            limit=37,
        )
        context_ids, context_total = _catalog_ids(
            client,
            asset_type="stock",
            scope="context",
            limit=7,
        )
        facets = client.get(
            "/api/v2/current/factor-library/facets",
            params={"asset_type": "stock"},
        ).json()

    assert asset_total > 37
    assert context_total > 7
    assert len(asset_ids) == asset_total == facets["scope_counts"]["asset"]
    assert len(context_ids) == context_total == facets["scope_counts"]["context"]
    assert len(set(asset_ids)) == len(asset_ids)
    assert len(set(context_ids)) == len(context_ids)
    assert set(asset_ids).isdisjoint(context_ids)


def test_factor_selection_resolution_is_ordered_exact_and_asset_neutral() -> None:
    with TestClient(create_app(_Reader())) as client:
        stock_ids, _ = _catalog_ids(
            client,
            asset_type="stock",
            scope="asset",
            limit=200,
        )
        etf_ids, _ = _catalog_ids(
            client,
            asset_type="etf",
            scope="asset",
            limit=200,
        )
        context_ids, _ = _catalog_ids(
            client,
            asset_type="etf",
            scope="context",
            limit=200,
        )
        assert stock_ids == etf_ids
        momentum = "xs.XS003_MOM_12_7"
        shared = next(
            definition_id for definition_id in stock_ids if definition_id != momentum
        )
        context = context_ids[0]
        requested = [context, momentum, shared, "not.a.real.factor"]
        response = client.post(
            "/api/v2/current/factor-selections/resolve",
            json={"asset_type": "etf", "definition_ids": requested},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["requested_definition_ids"] == requested
    assert [item["definition_id"] for item in payload["items"]] == [
        context,
        momentum,
        shared,
    ]
    assert payload["missing_definition_ids"] == ["not.a.real.factor"]
    assert len(payload["library_fingerprint"]) == 64


def test_factor_catalog_server_search_and_namespace_filters_compose() -> None:
    with TestClient(create_app(_Reader())) as client:
        response = client.get(
            "/api/v2/current/factor-library",
            params={
                "asset_type": "stock",
                "scope": "asset",
                "namespace": "core",
                "search": "momentum",
                "offset": 0,
                "limit": 5,
            },
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["total_count"] >= len(payload["items"])
    assert len(payload["items"]) <= 5
    assert all(item["namespace"] == "core" for item in payload["items"])


def test_every_frozen_factor_exposes_complete_research_information() -> None:
    registry = load_factor_registry()

    for definition in registry.definitions:
        detail = factor_definition_detail(definition.definition_id)
        construction = factor_construction_graph(definition.definition_id)

        assert detail.taxonomy.research_summary_zh.strip()
        assert detail.taxonomy.research_summary_en.strip()
        assert detail.taxonomy.primary_dimension_zh.strip()
        assert detail.taxonomy.primary_dimension_en.strip()
        assert detail.formula_display.formula_plain.strip()
        assert detail.formula_display.raw_formula_plain.strip()
        assert detail.formula_display.formula_steps
        assert detail.evidence_source
        assert len(detail.taxonomy.documentation_fingerprint) == 64
        assert len(detail.formula_display.display_fingerprint) == 64
        assert construction.nodes
        assert construction.root_fingerprint in {
            node.node_fingerprint for node in construction.nodes
        }
        assert construction.definition_id == definition.definition_id
