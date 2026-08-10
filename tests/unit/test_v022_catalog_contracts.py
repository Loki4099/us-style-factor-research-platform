from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine

from style_rotation.v022.catalog import (
    catalog_component_plan,
    diff_catalog_releases,
    lint_catalog_release,
    load_catalog_release,
)
from style_rotation.v022.contracts import (
    AggregationFamilySeed,
    CatalogBundle,
    CatalogReleaseManifest,
    RawInputSeed,
)
from style_rotation.v022.publication import (
    CatalogPublicationContext,
    publish_catalog_release,
)

MANIFEST = Path("v0.22/catalogs/releases/catalog_release.v0.22.0.json")


def test_m1_release_is_strict_complete_and_canonical() -> None:
    loaded = load_catalog_release(MANIFEST)
    lint = lint_catalog_release(MANIFEST)
    plan = catalog_component_plan(loaded.bundle)

    assert lint["status"] == "passed"
    assert all(lint["checks"].values())
    assert lint["component_count"] == 67
    assert len(loaded.bundle.raw_inputs.raw_inputs) == 9
    assert {item.family_key for item in loaded.bundle.aggregation.families} == {
        "single_signal_identity",
        "flat_equal_weight_mean",
        "hierarchical_weighted_mean",
        "directional_weighted_vote",
    }
    assert len(plan) == len(
        {
            (item.component_kind, item.component_key, item.component_version)
            for item in plan
        }
    )


def test_contracts_forbid_extra_fields_and_unsafe_release_paths() -> None:
    raw = load_catalog_release(MANIFEST).bundle.raw_inputs.raw_inputs[0].model_dump(mode="json")
    raw["unexpected"] = True
    with pytest.raises(ValidationError, match="extra_forbidden"):
        RawInputSeed.model_validate(raw)

    release = load_catalog_release(MANIFEST).bundle.release.model_dump(mode="json")
    release["files"][0]["path"] = "../outside.json"
    with pytest.raises(ValidationError, match="safe relative JSON path"):
        CatalogReleaseManifest.model_validate(release)


def test_deterministic_aggregation_rejects_target_and_training_axes() -> None:
    family = load_catalog_release(MANIFEST).bundle.aggregation.families[0].model_dump(mode="json")
    family["targets"] = [
        {
            "target_key": "illegal_target",
            "name": "Illegal target",
            "description": "A deterministic Aggregator cannot declare this axis.",
            "version_number": 1,
            "semantics": {"future_window": 20},
        }
    ]
    with pytest.raises(ValidationError, match="Deterministic aggregation"):
        AggregationFamilySeed.model_validate(family)


def test_processing_graph_rejects_non_adjacent_fixed_edge() -> None:
    document = deepcopy(load_catalog_release(MANIFEST).bundle.model_dump(mode="json"))
    document["release"]["expected_counts"]["processing_nodes"] = 1
    document["processing"]["nodes"] = [
        {
            "node_key": "illegal_stage_two_node",
            "variant_key": "illegal_stage_two_node_v1",
            "name": "Illegal Stage 2 node",
            "algorithm_identity": "test only",
            "parameters": {},
            "version_number": 1,
            "stage_no": 2,
            "implementation_key": "tests.illegal_stage_two_node",
            "implementation_version": "1",
            "determinism_policy": "deterministic",
            "cache_policy": "content_addressed",
            "execution_contract": {},
            "ports": [
                {
                    "port_key": "price_input",
                    "direction": "input",
                    "ordinal": 0,
                    "payload_contract_key": "market_price_scalar",
                    "binding_cardinality": "required",
                    "semantics": {},
                },
                {
                    "port_key": "signal_output",
                    "direction": "output",
                    "ordinal": 0,
                    "payload_contract_key": "final_signal_numeric",
                    "binding_cardinality": "required",
                    "semantics": {},
                },
            ],
            "input_bindings": [
                {
                    "input_port_key": "price_input",
                    "source_feature_variant_key": "adjusted_close",
                    "binding_role": "price",
                    "ordinal": 0,
                }
            ],
        }
    ]
    with pytest.raises(ValidationError, match="adjacent stages"):
        CatalogBundle.model_validate(document)


def test_catalog_diff_is_identity_stable_for_the_same_release() -> None:
    diff = diff_catalog_releases(MANIFEST, MANIFEST)

    assert not diff.added
    assert not diff.removed
    assert not diff.changed
    assert len(diff.unchanged) == 67


def test_catalog_publish_rejects_actor_claim_not_bound_to_auth_context() -> None:
    engine = Mock(spec=Engine)
    context = CatalogPublicationContext(
        actor_key="request_claimed_actor",
        reviewer_actor="local_researcher",
        trusted_local_authorization_bootstrap=True,
    )

    with pytest.raises(ValueError, match="Authenticated publisher"):
        publish_catalog_release(engine, MANIFEST, context=context)

    engine.begin.assert_not_called()
