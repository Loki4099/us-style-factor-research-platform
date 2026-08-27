from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest
from pydantic import ValidationError

from style_rotation.factor.library_contracts import FactorLibraryManifest
from style_rotation.v023.factor_library_catalog import (
    LEGACY_FIXED_SIGNAL_IDS,
    QLIB_ROLLING_FAMILIES,
    QLIB_WINDOWS,
    build_factor_library_manifest,
    lint_factor_library_manifest,
)

MANIFEST_PATH = Path("v0.23/catalogs/factor_library_manifest.v0.23.0.json")


def test_wp0_manifest_has_frozen_counts_and_no_disallowed_cards() -> None:
    manifest = build_factor_library_manifest()
    counts = Counter(item.namespace for item in manifest.definitions)

    assert len(manifest.definitions) == 215
    assert counts == {
        "core": 28,
        "qlib_alpha158_no_vwap_v0_9_7": 157,
        "xs": 11,
        "context": 19,
    }
    assert not any("VWAP" in item.definition_id for item in manifest.definitions)
    assert not any("LABEL" in item.definition_id for item in manifest.definitions)
    assert all(item.status.deployment_status == "research_only" for item in manifest.definitions)
    assert all(
        item.status.computability_status == "materializable"
        for item in manifest.definitions
    )


def test_qlib_names_order_and_critical_semantics_are_pinned() -> None:
    manifest = build_factor_library_manifest()
    qlib = [
        item
        for item in manifest.definitions
        if item.namespace == "qlib_alpha158_no_vwap_v0_9_7"
    ]
    expected_names = [
        "KMID",
        "KLEN",
        "KMID2",
        "KUP",
        "KUP2",
        "KLOW",
        "KLOW2",
        "KSFT",
        "KSFT2",
        "OPEN0",
        "HIGH0",
        "LOW0",
        *(f"{family}{window}" for family in QLIB_ROLLING_FAMILIES for window in QLIB_WINDOWS),
    ]

    assert [item.display_name for item in qlib] == expected_names
    by_name = {item.display_name: item for item in qlib}
    assert by_name["ROC5"].source_formula == "Ref(C,5)/C"
    assert by_name["BETA5"].raw_expression.args[0].op == "Slope"
    assert by_name["RANK5"].raw_expression.op == "TsRank"
    assert by_name["MIN5"].raw_expression.args[0].op == "TsMin"
    assert by_name["STD5"].raw_expression.args[0].params["ddof"] == 1
    assert by_name["STD5"].raw_expression.args[0].params["min_periods"] == 1


def test_every_expression_uses_registered_operator_and_stable_fingerprint() -> None:
    first = build_factor_library_manifest()
    second = build_factor_library_manifest()
    assert [item.expression_fingerprint for item in first.definitions] == [
        item.expression_fingerprint for item in second.definitions
    ]
    assert lint_factor_library_manifest(first)["status"] == "passed"


def test_manifest_rejects_unknown_operator_and_count_drift() -> None:
    document = build_factor_library_manifest().model_dump(mode="json")
    broken = deepcopy(document)
    broken["definitions"][0]["raw_expression"]["op"] = "UnknownOperator"
    with pytest.raises(ValidationError, match="unknown operators"):
        FactorLibraryManifest.model_validate(broken)

    broken = deepcopy(document)
    broken["definitions"].pop()
    with pytest.raises(ValidationError, match="Context count mismatch"):
        FactorLibraryManifest.model_validate(broken)


def test_checked_in_manifest_matches_generator() -> None:
    checked_in = FactorLibraryManifest.model_validate(
        json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    )
    generated = build_factor_library_manifest()
    assert checked_in.model_dump(mode="json") == generated.model_dump(mode="json")


def test_xs_raw_and_score_directions_remain_separate() -> None:
    definitions = {
        item.display_name: item
        for item in build_factor_library_manifest().definitions
        if item.namespace == "xs"
    }

    assert definitions["XS007_ST_REV_21"].raw_expression.op == "Sub"
    assert definitions["XS007_ST_REV_21"].score_transform is not None
    assert definitions["XS007_ST_REV_21"].score_transform.op == "Neg"
    assert definitions["XS013_LOW_BETA_FP"].history.required_history_sessions == 1262
    assert definitions["XS008_SAME_MONTH_5Y"].history.required_calendar_history == (
        "60 calendar months"
    )


def test_history_contract_identifies_factors_that_shift_the_2007_start() -> None:
    unavailable = {
        item.display_name: item.history.earliest_materializable_date
        for item in build_factor_library_manifest().definitions
        if not item.history.available_on_2007_01_01
    }

    assert unavailable == {
        "XS008_SAME_MONTH_5Y": "2010-01-04",
        "XS013_LOW_BETA_FP": "2010-01-06",
    }


def test_wp0_performance_budgets_are_absolute() -> None:
    budgets = json.loads(
        Path("v0.23/catalogs/performance_budgets.v0.23.0.json").read_text(
            encoding="utf-8"
        )
    )

    assert budgets["progress_heartbeat_seconds_max"] == 30
    assert len(budgets["budgets"]) == 5
    for budget in budgets["budgets"]:
        assert budget["wall_p95_seconds_max"] > 0
        assert budget["peak_rss_bytes_max"] > 0
        assert budget["durable_bytes_max"] > 0
        assert budget["temporary_bytes_max"] > 0
        assert budget["durable_object_count_max"] > 0


def test_signed_alias_evidence_prevents_duplicate_factor_cards() -> None:
    evidence = json.loads(
        Path("v0.23/evidence/factor_library_signed_aliases.v0.23.0.json").read_text(
            encoding="utf-8"
        )
    )
    active_ids = {
        item.definition_id for item in build_factor_library_manifest().definitions
    }

    assert evidence["pair_count"] == 11
    assert len({item["upstream"] for item in evidence["pairs"]}) == 11
    assert all(
        item["negative"] not in active_ids and item["positive"] not in active_ids
        for item in evidence["pairs"]
    )


def test_legacy_mapping_names_all_retired_fixed_signals() -> None:
    manifest = build_factor_library_manifest()
    retired = {
        item.old_id for item in manifest.legacy_mappings if item.relationship == "retired"
    }

    assert len(LEGACY_FIXED_SIGNAL_IDS) == 51
    assert retired == set(LEGACY_FIXED_SIGNAL_IDS)


def test_checked_in_oracle_sources_match_frozen_hashes() -> None:
    evidence = json.loads(
        Path(
            "v0.23/evidence/factor_library_wp0_source_freeze.v0.23.0.json"
        ).read_text(encoding="utf-8")
    )
    local_sources = {
        item.get("path", item.get("local_path")): item["sha256"]
        for item in evidence["sources"]
        if str(item.get("path", item.get("local_path", ""))).startswith(
            ("v0.22/", "v0.23/")
        )
    }

    for path, expected_hash in local_sources.items():
        assert sha256(Path(path).read_bytes()).hexdigest() == expected_hash


def test_wp1_raw_catalog_covers_every_manifest_field() -> None:
    catalog = json.loads(
        Path("v0.23/catalogs/raw_inputs.v0.23.0.json").read_text(encoding="utf-8")
    )
    available = {
        item["input_key"]
        for group in ("raw_inputs", "reference_inputs")
        for item in catalog[group]
    }

    def walk(node: object) -> list[dict[str, object]]:
        if not isinstance(node, dict):
            return []
        return [node, *(child for arg in node.get("args", []) for child in walk(arg))]

    fields = {
        str(node["params"]["field_key"])
        for definition in build_factor_library_manifest().definitions
        for expression in (
            definition.raw_expression,
            *((definition.score_transform,) if definition.score_transform else ()),
        )
        for node in walk(expression.model_dump(mode="json"))
        if node.get("op") == "Field"
    }

    assert fields - {"raw_factor_value"} <= available
    assert "vwap" not in available
    assert catalog["runtime_contract"]["implicit_aliases"] is False


def test_wp1_volume_identities_and_payloads_are_not_interchangeable() -> None:
    raw = json.loads(
        Path("v0.23/catalogs/raw_inputs.v0.23.0.json").read_text(encoding="utf-8")
    )
    inputs = {item["input_key"]: item for item in raw["raw_inputs"]}
    payloads = json.loads(
        Path("v0.23/catalogs/payload_contracts.v0.23.0.json").read_text(
            encoding="utf-8"
        )
    )

    assert inputs["volume_provider_split_normalized"]["source"] == (
        "data.daily_bar.volume_raw"
    )
    assert inputs["volume_qlib_adjusted"]["formula"] == (
        "volume_provider_split_normalized/adjustment_factor"
    )
    assert raw["runtime_contract"]["volume_identity_substitution_allowed"] is False
    contracts = {item["contract_key"]: item for item in payloads["contracts"]}
    assert contracts["factor_numeric_decimal_q18_v1"]["dtype"] == "decimal(38,18)"
    assert contracts["model_feature_numeric_float64_v1"]["dtype"] == "float64"
    assert contracts["model_feature_numeric_float64_v1"]["quantize_before_model_input"] is False
