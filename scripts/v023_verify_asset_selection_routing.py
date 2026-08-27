from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import text
from style_rotation.runtime.workspace_context import (
    AssetSelectionRejected,
    GraphWorkspaceContextResolver,
)

from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine

ROOT = Path(__file__).resolve().parents[1]
ETF_MANIFEST = ROOT / "v0.23" / "manifests" / "us_etf_exact20_v1.json"
ACTOR = "codex-v023-asset-routing-canary"


def main() -> int:
    manifest = json.loads(ETF_MANIFEST.read_text(encoding="utf-8"))
    etf_ids = tuple(uuid.UUID(item["security_id"]) for item in manifest["members"])
    engine = create_postgres_engine(get_settings().database_url)
    resolver = GraphWorkspaceContextResolver()
    try:
        with engine.connect() as connection:
            stock_ids = tuple(
                connection.scalars(
                    text(
                        """
                        SELECT DISTINCT profile.security_id
                          FROM catalog.security_profile profile
                         WHERE profile.symbol IN ('A', 'AAPL')
                         ORDER BY profile.security_id
                        """
                    )
                ).all()
            )
        if len(stock_ids) != 2:
            raise RuntimeError(f"Expected two stock identities, found {len(stock_ids)}")

        try:
            stock = _resolve_rolled_back(engine, resolver, stock_ids)
        except AssetSelectionRejected as error:
            raise RuntimeError(
                json.dumps(
                    {
                        "stock_security_ids": [str(value) for value in stock_ids],
                        "code": error.code,
                        "details": error.details,
                    },
                    default=str,
                    sort_keys=True,
                )
            ) from error
        etf = _resolve_rolled_back(engine, resolver, etf_ids)
        if stock["registry_catalog_version"] != "0.22.3":
            raise AssertionError(stock)
        if stock["dataset_key"] != "us_sp500_historical_daily_free_research_v1":
            raise AssertionError(stock)
        if etf["registry_catalog_version"] != "0.23.4":
            raise AssertionError(etf)
        if etf["dataset_key"] != "us_etf_daily_market_exact20":
            raise AssertionError(etf)
        if stock["member_count"] != 2 or etf["member_count"] != 20:
            raise AssertionError({"stock": stock, "etf": etf})

        mixed_rejection = _mixed_rejection_rolled_back(engine, resolver, (stock_ids[0], etf_ids[0]))
        if mixed_rejection["code"] != "asset_selection_mixed_group":
            raise AssertionError(mixed_rejection)
        print(
            json.dumps(
                {
                    "contract_version": "v0.23.asset_selection.routing_canary.v1",
                    "result": "PASS",
                    "transaction_policy": "rollback_after_each_probe",
                    "stock": stock,
                    "etf_exact20": etf,
                    "mixed_selection": mixed_rejection,
                },
                indent=2,
                sort_keys=True,
            )
        )
    finally:
        engine.dispose()
    return 0


def _resolve_rolled_back(
    engine: Any,
    resolver: GraphWorkspaceContextResolver,
    security_ids: tuple[uuid.UUID, ...],
) -> dict[str, Any]:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            resolved = resolver.resolve_explicit_selection_for_securities(
                connection,
                security_ids=security_ids,
                data_input_keys=("canonical_market_bars",),
                created_by=ACTOR,
            )
            asset = resolved.asset_context_document
            binding = resolved.resolved_data_binding_document["bindings"][0]
            return {
                "registry_catalog_version": asset["asset_registry_catalog_version"],
                "registry_release_id": asset["asset_registry_release_id"],
                "selection_group": asset["selection_group"],
                "member_count": len(asset["members"]),
                "dataset_key": binding["dataset_key"],
                "dataset_publication_id": binding["dataset_publication_id"],
            }
        finally:
            transaction.rollback()


def _mixed_rejection_rolled_back(
    engine: Any,
    resolver: GraphWorkspaceContextResolver,
    security_ids: tuple[uuid.UUID, ...],
) -> dict[str, Any]:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            try:
                resolver.resolve_explicit_selection_for_securities(
                    connection,
                    security_ids=security_ids,
                    data_input_keys=("canonical_market_bars",),
                    created_by=ACTOR,
                )
            except AssetSelectionRejected as error:
                return {"code": error.code, "details": error.details}
            raise AssertionError("Mixed stock/ETF selection was unexpectedly accepted")
        finally:
            transaction.rollback()


if __name__ == "__main__":
    raise SystemExit(main())
