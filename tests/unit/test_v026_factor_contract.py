import hashlib
import json
import shutil
from copy import deepcopy
from pathlib import Path

import pytest

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.factor_selection_migration import preview_factor_selection_migration
from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.config.contract_release import load_contract_release
from style_rotation.config.current_release import validate_current_release_repository
from style_rotation.factor.catalog_queries import search_catalog, validate_catalog_selection
from style_rotation.factor.documentation import research_taxonomy
from style_rotation.factor.library_contracts import FactorRegistry

ROOT = Path(__file__).resolve().parents[2]
CANDIDATE = ROOT / "v0.26/contracts"


@pytest.fixture(scope="module")
def registry():
    return FactorRegistry.model_validate_json(
        (CANDIDATE / "registries/factors.v0.26.0.json").read_text(encoding="utf-8")
    )


@pytest.fixture(scope="module")
def products():
    return json.loads(
        (ROOT / "v0.26/inventory/active-product-details.json").read_text(encoding="utf-8")
    )


def test_candidate_is_self_contained_and_current_release_unchanged(registry):
    candidate = load_contract_release(CANDIDATE / "contract_release.v0.26.0.json")
    assert candidate.contract_version == "0.26.0"
    assert candidate.governance.freeze_status == "candidate_not_active"
    assert validate_current_release_repository(ROOT).contract_version == "0.25.0"
    old = json.loads((ROOT / "v0.25/registries/factors.v0.25.0.json").read_text(encoding="utf-8"))
    new = json.loads((CANDIDATE / "registries/factors.v0.26.0.json").read_text(encoding="utf-8"))
    for key in (
        "operator_registry",
        "input_contract",
        "materialization_contract",
    ):
        assert new[key] == old[key], key
    assert new["definitions"][:-1] == old["definitions"]
    assert new["feature_packs"][:-1] == old["feature_packs"]
    assert len(registry.catalog.entries) == 223
    assert len(search_catalog(registry.catalog)) == 220


def test_classification_is_explicit_and_preserves_legacy_model_groups(registry):
    entries = {e.factor_id: e for e in registry.catalog.entries}
    assert entries["core.relative_dollar_volume.w20"].category == "volume_liquidity"
    assert entries["xs.XS020_VOLUME_SHOCK_50D"].category == "volume_liquidity"
    assert entries["xs.XS013_LOW_BETA_FP"].category == "risk"
    assert entries["qlib.v0_9_7.BETA5"].category == "trend_momentum"
    assert entries["context.RSP_SPY_REL_LOGRET_63"].scope == "market_technical"
    assert entries["context.YC_10Y2Y_SLOPE"].visibility == "historical_only"
    for definition in registry.definitions:
        assert (
            entries[definition.definition_id].legacy_model_dimension
            == research_taxonomy(definition).primary_dimension_key
        )
    assert sum(e.collection == "qlib_alpha158" for e in entries.values()) == 157


@pytest.mark.parametrize(
    "query", ["RSP/SPY", "rsp spy", "RSP-SPY", "相对对数收益", "relative log return"]
)
def test_bilingual_search_and_separator_aliases(registry, query):
    assert "context.RSP_SPY_REL_LOGRET_63" in {
        e.factor_id for e in search_catalog(registry.catalog, query)
    }


def test_search_filters_and_historical_exclusion(registry):
    assert not search_catalog(registry.catalog, "YC_10Y")
    assert not search_catalog(registry.catalog, "rsp/spy", scope="asset_technical")
    assert len(search_catalog(registry.catalog, collection="qlib_alpha158")) == 157
    for entry in search_catalog(registry.catalog):
        assert entry.factor_id in {
            e.factor_id for e in search_catalog(registry.catalog, entry.name.zh)
        }
        assert entry.factor_id in {
            e.factor_id for e in search_catalog(registry.catalog, entry.name.en)
        }
        assert search_catalog(registry.catalog, entry.factor_id)[0].factor_id == entry.factor_id


@pytest.mark.parametrize("index", range(11))
def test_existing_product_conversion_preserves_strategy_and_source_evidence(
    registry, products, index
):
    old_doc = products[index]["detail"]["method"]["strategy"]["parameters"]
    old = FrameworkExperimentSelection.model_validate(old_doc)
    snapshot = deepcopy(old.model_dump(mode="json"))
    receipt = preview_factor_selection_migration(old, registry.catalog)
    assert old.model_dump(mode="json") == snapshot
    assert receipt.selection.investment == old.investment
    assert receipt.selection.execution == old.execution
    for old_branch, branch in zip(old.branches, receipt.selection.branches, strict=True):
        assert branch.model_dump(mode="json", exclude={"signals"}) == old_branch.model_dump(
            mode="json", exclude={"signals"}
        )
        assert branch.signals.model == old_branch.signals.model
        assert receipt.legacy_source_bindings[branch.framework] == tuple(
            s.model_dump(mode="json") for s in old_branch.signals.sources
        )
        assert "sources" not in branch.signals.model_dump()
        assert all("source_key" not in f.model_dump() for f in branch.signals.factors)


def test_unknown_reference_never_silently_maps_to_investment(registry, products):
    doc = deepcopy(products[1]["detail"]["method"]["strategy"]["parameters"])
    doc["branches"][1]["signals"]["sources"][0]["selection"]["subject_keys"] = ["unknown:security"]
    with pytest.raises(ValueError, match="no_unique_preset"):
        preview_factor_selection_migration(
            FrameworkExperimentSelection.model_validate(doc), registry.catalog
        )


def test_source_injection_hidden_factor_and_market_rank_rejected(registry, products):
    old = FrameworkExperimentSelection.model_validate(
        products[1]["detail"]["method"]["strategy"]["parameters"]
    )
    doc = preview_factor_selection_migration(old, registry.catalog).selection.model_dump(
        mode="json"
    )
    injected = deepcopy(doc)
    injected["branches"][0]["signals"]["sources"] = []
    with pytest.raises(ValueError, match="extra_forbidden"):
        FactorExperimentSelection.model_validate(injected)
    doc["branches"][1]["signals"]["factors"][0]["factor_id"] = "context.YC_10Y2Y_SLOPE"
    with pytest.raises(ValueError, match="factor_not_selectable"):
        validate_catalog_selection(FactorExperimentSelection.model_validate(doc), registry.catalog)
    doc["branches"][1]["signals"]["factors"][0]["factor_id"] = "context.RSP_SPY_REL_LOGRET_63"
    doc["branches"][1]["signals"]["factors"][0]["transforms"] = [
        {"transform": "cs_rank", "direction": 1}
    ]
    with pytest.raises(ValueError, match="cross_sectional_transform"):
        validate_catalog_selection(FactorExperimentSelection.model_validate(doc), registry.catalog)


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("missing_entry", "coverage_incomplete"),
        ("missing_input", "input_closure_mismatch"),
        ("wrong_subject", "fixed_reference_differs"),
        ("macro_visible", "historical_only"),
        ("old_policy", "policy_generation_differs"),
    ],
)
def test_rehashed_candidate_semantic_drift_rejected(tmp_path, mutation, reason):
    folder = tmp_path / "contracts"
    shutil.copytree(CANDIDATE, folder)
    manifest_path = folder / "contract_release.v0.26.0.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for component in manifest["components"]:
        path = folder / component["path"]
        document = json.loads(path.read_text(encoding="utf-8"))
        if mutation == "old_policy" and component["kind"] in {
            "factors",
            "data_contracts",
            "assets",
        }:
            old_path = ROOT / "v0.25" / component["path"].replace("v0.26.0", "v0.25.0")
            document["framework_inputs"] = json.loads(old_path.read_text(encoding="utf-8"))[
                "framework_inputs"
            ]
        elif component["kind"] == "factors":
            entries = document["catalog"]["entries"]
            entry = next(e for e in entries if e["factor_id"] == "context.RSP_SPY_REL_LOGRET_63")
            if mutation == "missing_entry":
                entries.remove(entry)
            if mutation == "missing_input":
                entry["inputs"].pop()
            if mutation == "wrong_subject":
                entry["inputs"][0]["subject_key"] = "v024:spy"
            if mutation == "macro_visible":
                next(e for e in entries if e["scope"] == "macro")["visibility"] = "selectable"
        path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        component["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match=reason):
        load_contract_release(manifest_path)
