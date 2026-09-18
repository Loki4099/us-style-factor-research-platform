"""Pure, fail-closed v0.25 configuration conversion preview; never writes products."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.catalog_contract import FactorCatalogContract
from style_rotation.factor.catalog_queries import validate_catalog_selection


@dataclass(frozen=True)
class FactorSelectionMigration:
    original_selection_fingerprint: str
    selection: FactorExperimentSelection
    # Frozen grouping by branch and model input order, separate from display labels.
    legacy_model_dimensions: dict[str, tuple[str, ...]]
    factor_mapping: dict[str, str]
    legacy_source_bindings: dict[str, tuple[dict[str, Any], ...]]


def preview_factor_selection_migration(
    original: FrameworkExperimentSelection,
    catalog: FactorCatalogContract,
) -> FactorSelectionMigration:
    entries = {entry.factor_id: entry for entry in catalog.entries}
    branches: list[dict[str, Any]] = []
    dimensions: dict[str, tuple[str, ...]] = {}
    mapping = {}
    source_bindings: dict[str, tuple[dict[str, Any], ...]] = {}
    for branch in original.branches:
        sources = {s.source_key: s for s in branch.signals.sources}
        source_bindings[branch.framework] = tuple(
            source.model_dump(mode="json") for source in branch.signals.sources
        )
        factors = []
        modes = set()
        for factor in branch.signals.factors:
            source = sources[factor.source_key]
            if source.dataset_role != "valuation_market":
                raise ValueError("legacy_source_requires_explicit_migration_review")
            entry = entries.get(factor.definition_id)
            if entry is None or entry.visibility != "selectable":
                raise ValueError("legacy_factor_is_not_selectable")
            same_assets = (
                source.activation_channel == original.investment.activation_channel
                and source.selection == original.investment.selection
            )
            if same_assets and entry.output == "analysis_assets":
                target = entry
                modes.add("assets")
            elif source.selection.mode == "subset" and len(source.selection.subject_keys) == 1:
                subject = source.selection.subject_keys[0]
                candidates = [
                    e
                    for e in catalog.entries
                    if (
                        e.formula_definition_id == factor.definition_id
                        and e.visibility == "selectable"
                        and e.output == "market_series"
                        and all(
                            i.binding == "fixed_security" and i.subject_key == subject
                            for i in e.inputs
                        )
                    )
                ]
                if len(candidates) != 1:
                    raise ValueError("legacy_fixed_source_has_no_unique_preset")
                target = candidates[0]
                modes.add("market")
            else:
                raise ValueError("legacy_source_requires_explicit_migration_review")
            factors.append(
                {
                    "signal_key": factor.signal_key,
                    "factor_id": target.factor_id,
                    "transforms": [t.model_dump(mode="json") for t in factor.transforms],
                }
            )
            mapping[branch.framework + ":" + factor.signal_key] = target.factor_id
        output = branch.signals.output
        if branch.framework == "cross_sectional":
            if output.method != "same_security_identity" or modes != {"assets"}:
                raise ValueError("legacy_output_requires_explicit_migration_review")
            new_output = "investment_security"
        elif modes == {"market"} and output.method == "single_subject":
            # Multiple source subjects formerly failed single_subject; do not reinterpret them.
            subjects = {s.selection.subject_keys for s in sources.values()}
            if len(subjects) != 1:
                raise ValueError("legacy_scalar_has_multiple_subjects")
            new_output = "market_scalar"
        elif modes == {"assets"} and output.method == "equal_weight_subject_mean":
            new_output = "equal_weight_analysis_assets"
        else:
            raise ValueError("legacy_output_requires_explicit_migration_review")
        converted = branch.model_dump(mode="json")
        converted["signals"] = {
            "factors": factors,
            "model": branch.signals.model.model_dump(mode="json"),
            "output": new_output,
        }
        branches.append(converted)
        old_by_signal = {f.signal_key: f.definition_id for f in branch.signals.factors}
        dimensions[branch.framework] = tuple(
            entries[old_by_signal[key]].legacy_model_dimension
            for key in branch.signals.model.ordered_signal_keys
        )
        if branch.signals.model.family_key == "hierarchical_weighted_mean":
            converted["signals"]["model_dimension_keys"] = dimensions[branch.framework]
            converted["signals"]["dimension_policy"] = "v025_snapshot"
    result = FactorExperimentSelection.model_validate(
        {
            "schema_version": "v0.26.framework_experiment.v1",
            "investment": original.investment.model_dump(mode="json"),
            "branches": branches,
            "execution": original.execution.model_dump(mode="json"),
        }
    )
    validate_catalog_selection(result, catalog)
    return FactorSelectionMigration(
        sha256_hexdigest(original.model_dump(mode="json")),
        result,
        dimensions,
        mapping,
        source_bindings,
    )
