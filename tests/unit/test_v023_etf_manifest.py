from pathlib import Path

import pytest

from style_rotation.v023.etf_manifest import EtfManifest, load_etf_manifest

MANIFEST = Path("v0.23/manifests/us_common_etf_research_v1.json")


def test_frozen_etf_manifest_is_exact_and_policy_bound() -> None:
    manifest = load_etf_manifest(MANIFEST)

    assert len(manifest.members) == 80
    assert sum(item.catalog_status == "v023_addition" for item in manifest.members) == 28
    assert all(
        item.identity_status == "evidence_required"
        for item in manifest.members
        if item.catalog_status == "v023_addition"
    )
    assert manifest.evaluation_start == "2007-01-03"
    assert manifest.required_consecutive_completed_xnys_sessions == 504
    assert manifest.legacy_etf_v6_policy == "read_only_preserved"
    assert len(manifest.fingerprint) == 64
    assert {"IVV", "VOO", "BND", "BIL", "SMH", "XBI"}.issubset(
        {item.symbol for item in manifest.members}
    )
    assert all(
        item.research_level != "strategy_ready_standard"
        for item in manifest.members
        if item.subtype
        in {
            "physical_commodity_trust",
            "commodity_futures_pool",
            "currency_etp",
            "digital_asset_etp",
        }
    )


def test_manifest_rejects_special_product_in_standard_cohort() -> None:
    document = load_etf_manifest(MANIFEST).model_dump(mode="json")
    member = next(item for item in document["members"] if item["symbol"] == "GLD")
    member["research_level"] = "strategy_ready_standard"

    with pytest.raises(ValueError, match="subtype/research level mismatch"):
        EtfManifest.model_validate(document)
