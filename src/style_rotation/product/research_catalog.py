from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from style_rotation.factor.library_catalog import build_factor_library_manifest
from style_rotation.position.exit_policy import PositionExitMode


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ResearchProductMetrics(_FrozenModel):
    cagr: float
    sharpe: float
    maximum_drawdown: float


class ResearchProductDefinition(_FrozenModel):
    product_key: str = Field(pattern=r"^us\.research\.xb06\.[a-z0-9_]+$")
    candidate_id: str = Field(min_length=1)
    display_name: str = Field(min_length=1)
    description: str = Field(min_length=1)
    candidate_type: Literal[
        "raw_single_factor", "single_factor_model", "multifactor_model", "fixed_capital_sleeve"
    ]
    frequency: Literal["weekly", "monthly", "mixed_union"]
    target: str = Field(min_length=1)
    top_k: Literal[20]
    primary_cost_bps: Literal[5, 10]
    factor_ids: tuple[str, ...]
    context_ids: tuple[str, ...] = ()
    aggregation: dict[str, Any]
    source_strategy_id: str | None
    p00_policy: Literal["P00_SYNC", "P00_WEEKLY_UNION"]
    metrics: ResearchProductMetrics
    runtime_state: Literal["research_ready"]


class ResearchProductCatalog(_FrozenModel):
    schema_: Literal["migratory-bird.research-product-catalog.v1"] = Field(alias="schema")
    catalog_key: Literal["us.xb06.final-research-products"]
    catalog_version: str
    market_key: Literal["US"]
    source_program: Literal["XB06"]
    source_repository: str
    source_registry: dict[str, str]
    source_path_metrics: dict[str, str]
    source_manifest: dict[str, str]
    source_exit_registry: dict[str, str]
    governance: dict[str, Any]
    shared_execution: dict[str, Any]
    preprocessing: dict[str, Any]
    training: dict[str, Any]
    canonical_factors: dict[str, str]
    defense_axes: dict[str, Any]
    products: tuple[ResearchProductDefinition, ...]

    @model_validator(mode="after")
    def validate_frozen_contract(self) -> Self:
        if len(self.products) != 10:
            raise ValueError("XB06 research catalog must expose exactly ten products")
        if len({item.product_key for item in self.products}) != len(self.products):
            raise ValueError("research product keys must be unique")
        if len({item.candidate_id for item in self.products}) != len(self.products):
            raise ValueError("XB06 candidate ids must be unique")
        if self.governance != {
            "product_scope": "research",
            "scientific_status": "research_only",
            "live_trading_authorized": False,
            "performance_gate": "none",
            "catalog_visibility": "visible",
            "default_selected": False,
            "user_selectable": True,
        }:
            raise ValueError("research-only governance contract changed")
        if self.defense_axes != {
            "portfolio_risk": ["NONE", "P00_RSP_SPY63"],
            "position_exit": ["NONE", "STOP_ATR2", "TAKE_ATR3", "BOTH_ATR2_ATR3"],
            "default_portfolio_risk": "NONE",
            "default_position_exit": "NONE",
            "explicit_combination_required": True,
        }:
            raise ValueError("independent defense axes changed")
        if set(self.defense_axes["position_exit"]) != {mode.value for mode in PositionExitMode}:
            raise ValueError("position-exit catalog and runtime engine disagree")
        known_factors = {
            item.definition_id for item in build_factor_library_manifest().definitions
        }
        referenced = {
            factor_id
            for product in self.products
            for factor_id in (*product.factor_ids, *product.context_ids)
        }
        missing = sorted(referenced - known_factors)
        if missing:
            raise ValueError(f"unknown canonical factors: {missing}")
        blend = next(
            item for item in self.products if item.candidate_type == "fixed_capital_sleeve"
        )
        if blend.aggregation != {
            "kind": "fixed_capital_sleeve",
            "components": ["MOM12_7_D0_W", "C01_P3_LGBM_M"],
            "weights": [0.5, 0.5],
        }:
            raise ValueError("XB06 blend must remain the frozen MOMW/C01 50/50 recipe")
        return self


def default_research_product_catalog_path() -> Path:
    return (
        Path(__file__).resolve().parents[3]
        / "v0.23/catalogs/current/research_products/xb06.v1.json"
    )


@lru_cache(maxsize=1)
def research_product_catalog() -> ResearchProductCatalog:
    payload = json.loads(default_research_product_catalog_path().read_text(encoding="utf-8"))
    return ResearchProductCatalog.model_validate(payload)


def research_product_catalog_payload() -> dict[str, Any]:
    catalog = research_product_catalog()
    return catalog.model_dump(by_alias=True, mode="json")
