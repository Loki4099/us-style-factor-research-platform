"""Queries and admission checks for an explicitly supplied catalog (no activation)."""

from __future__ import annotations

import re
import unicodedata

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.factor.catalog_contract import FactorCatalogContract, FactorCatalogEntry


def _normalized(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def search_catalog(
    catalog: FactorCatalogContract,
    query: str = "",
    *,
    scope: str | None = None,
    collection: str | None = None,
    category: str | None = None,
) -> tuple[FactorCatalogEntry, ...]:
    """One bilingual search surface; original codes remain searchable aliases."""
    normalized = _normalized(query)
    ranked: list[tuple[int, str, FactorCatalogEntry]] = []
    for entry in catalog.entries:
        if entry.visibility != "selectable":
            continue
        if scope is not None and scope != entry.scope:
            continue
        if collection is not None and collection != entry.collection:
            continue
        if category is not None and category != entry.category:
            continue
        names = (entry.factor_id, entry.name.zh, entry.name.en, *entry.aliases)
        category_label = catalog.categories[entry.category]
        collection_label = catalog.collections[entry.collection]
        values = tuple(
            _normalized(s)
            for s in (
                *names,
                category_label.zh,
                category_label.en,
                collection_label.zh,
                collection_label.en,
            )
        )
        if normalized and not any(normalized in value for value in values):
            continue
        score = (
            0
            if normalized in values
            else (1 if any(value.startswith(normalized) for value in values) else 2)
        )
        ranked.append((score, entry.factor_id, entry))
    return tuple(e for _, _, e in sorted(ranked, key=lambda row: (row[0], row[1])))


def validate_catalog_selection(
    selection: FactorExperimentSelection,
    catalog: FactorCatalogContract,
) -> None:
    entries = {entry.factor_id: entry for entry in catalog.entries}
    for branch in selection.branches:
        selected = []
        for factor in branch.signals.factors:
            entry = entries.get(factor.factor_id)
            if entry is None or entry.visibility != "selectable":
                raise ValueError(f"factor_not_selectable:{factor.factor_id}")
            if entry.output == "market_series" and any(
                t.transform in {"cs_rank", "cs_zscore"} for t in factor.transforms
            ):
                raise ValueError("market_factor_cannot_use_cross_sectional_transform")
            selected.append(entry)
        if branch.signals.output == "market_scalar" and any(
            e.output != "market_series" for e in selected
        ):
            raise ValueError("market_scalar_requires_market_factors")
        if branch.signals.output == "equal_weight_analysis_assets" and not any(
            e.output == "analysis_assets" for e in selected
        ):
            raise ValueError("asset_mean_requires_asset_factors")
        if branch.framework == "cross_sectional" and not any(
            e.output == "analysis_assets" for e in selected
        ):
            raise ValueError("cross_sectional_selection_requires_asset_varying_input")
