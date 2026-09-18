from __future__ import annotations

import json
import subprocess
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.factor.library_catalog import (
    FACTOR_REGISTRY_PATH,
    lint_factor_registry,
    load_factor_registry,
)
from style_rotation.factor.library_contracts import (
    FactorRegistry,
    derived_input_fingerprint,
    factor_expression_fingerprint,
    feature_pack_fingerprint,
    walk_expression,
)

pytestmark = pytest.mark.usefixtures("frozen_v024_runtime")


def test_registry_is_the_single_active_factor_and_pack_contract() -> None:
    registry = load_factor_registry()
    counts = Counter(item.namespace for item in registry.definitions)

    assert registry.schema_version == "v0.24.factor_registry.v4"
    assert registry.contract_kind == "factors"
    assert registry.contract_version == "0.24.0"
    assert len(registry.definitions) == 216
    assert counts == {
        "core": 28,
        "qlib_alpha158_no_vwap_v0_9_7": 157,
        "xs": 11,
        "context": 20,
    }
    assert len(registry.operator_registry) == 53
    assert len(registry.feature_packs) == 8
    assert all(
        item.applicable_asset_types == ("stock", "adr", "etf", "etp")
        for item in registry.definitions
        if item.namespace != "context"
    )
    assert lint_factor_registry(registry)["status"] == "passed"


def test_tradable_definitions_use_security_identity_and_only_canonical_fields() -> None:
    registry = load_factor_registry()
    canonical = set(registry.input_contract.canonical_field_keys)
    score_fields = set(registry.input_contract.score_transform_field_keys)

    assert registry.input_contract.subject_identity == "security_sid"
    assert registry.input_contract.row_key == ("security_sid", "session_date")
    assert registry.input_contract.required_asset_pool_lineage == (
        "asset_pool_revision_id",
        "data_binding_set_id",
        "quality_gate_id",
    )
    assert all(
        item.entity_axis == "security_panel"
        for item in registry.definitions
        if item.namespace != "context"
    )
    for definition in registry.definitions:
        raw_fields = {
            node.params["field_key"]
            for node in walk_expression(definition.raw_expression)
            if node.op == "Field"
        }
        assert raw_fields <= canonical
        if definition.score_transform is not None:
            score = {
                node.params["field_key"]
                for node in walk_expression(definition.score_transform)
                if node.op == "Field"
            }
            assert score <= canonical | score_fields

    forbidden = {
        "close_raw",
        "close_split_adjusted",
        "volume_qlib_adjusted",
        "VIX.close_raw",
        "FRED.DGS10",
        "FRED.DGS3MO",
        "FRED.DGS2",
        "eligible_universe.log_return_1d",
    }
    assert not forbidden.intersection(canonical)
    assert {
        "close_provider_split_normalized",
        "volume_provider_split_normalized",
        "vix.close_reference",
        "dgs10.annual_rate_percent",
        "dgs3mo.annual_rate_percent",
        "dgs2.annual_rate_percent",
    } <= canonical


def test_reference_inputs_declare_roles_and_subjects_without_restricting_factor_use() -> None:
    registry = load_factor_registry()
    bindings = {item.input_key: item for item in registry.input_contract.input_bindings}

    assert bindings["market_benchmark.close_adj"].dataset_role == "benchmark_market"
    assert bindings["market_benchmark.close_adj"].subject_security_key is None
    assert bindings["SPY.close_adj"].dataset_role == "benchmark_market"
    assert bindings["SPY.close_adj"].subject_security_key == "v024:spy"
    assert bindings["RSP.close_adj"].dataset_role == "equal_weight_benchmark"
    assert bindings["RSP.close_adj"].subject_security_key == "v024:rsp"
    assert bindings["dgs3mo.annual_rate_percent"].dataset_role == "treasury_3mo"
    assert bindings["dgs3mo.annual_rate_percent"].dataset_subject_key == "dgs3mo_daily"
    source_factor = next(
        item
        for item in registry.definitions
        if item.definition_id == "context.RSP_SPY_REL_LOGRET_63"
    )
    assert source_factor.applicable_asset_types == ("global_context",)


def test_qlib_adjusted_volume_is_one_fingerprinted_inline_derivation() -> None:
    registry = load_factor_registry()
    assert len(registry.input_contract.derived_inputs) == 1
    derivation = registry.input_contract.derived_inputs[0]

    assert derivation.derived_key == "qlib_adjusted_volume"
    assert derivation.formula == (
        "volume_provider_split_normalized / adjustment_factor"
    )
    assert derivation.derivation_fingerprint == derived_input_fingerprint(derivation)
    assert derivation.expression.op == "Div"
    assert [item.params["field_key"] for item in derivation.expression.args] == [
        "volume_provider_split_normalized",
        "adjustment_factor",
    ]
    assert "preserving nominal turnover" in derivation.purpose

    qlib_volume = next(
        item for item in registry.definitions if item.definition_id == "qlib.v0_9_7.VMA5"
    )
    fields = {
        node.params["field_key"]
        for node in walk_expression(qlib_volume.raw_expression)
        if node.op == "Field"
    }
    assert {"volume_provider_split_normalized", "adjustment_factor"} <= fields


def test_expression_fingerprint_recompute_is_deterministic() -> None:
    registry = load_factor_registry()
    operators = {item.operator_key: item for item in registry.operator_registry}

    assert registry.definitions[0].definition_id == "core.total_return.w5"
    assert registry.definitions[0].expression_fingerprint == (
        "4fae61d53ae272d749781b4b79bc0268284f9835677730d11c728faa07380514"
    )
    assert registry.definitions[0].expression_fingerprint != (
        "f051ac07882a3fcde65b21115b23f045531c95dd8c9edc8a1eb686578fd4a4ad"
    )
    assert all(
        item.expression_fingerprint == factor_expression_fingerprint(item, operators)
        for item in registry.definitions
    )


def test_pack_order_references_and_existing_semantic_fingerprints_are_stable() -> None:
    registry = load_factor_registry()
    definitions = {item.definition_id for item in registry.definitions}
    packs = {item.pack_key: item for item in registry.feature_packs}

    assert set(packs) == {
        "core_technical_28",
        "alpha157_no_vwap",
        "alpha_candlestick_12",
        "alpha_price_rolling_115",
        "alpha_volume_rolling_30",
        "xs_market_11",
        "ohlcv_research_196",
        "market_context_20",
    }
    assert all(set(item.ordered_definition_ids) <= definitions for item in packs.values())
    assert all(
        item.pack_fingerprint == feature_pack_fingerprint(item)
        for item in packs.values()
    )
    assert packs["core_technical_28"].pack_fingerprint == (
        "3b8fa16b4a348d09003db37f4833058e1bfdf91890f5d28516568bd40645f900"
    )
    assert len(packs["ohlcv_research_196"].ordered_definition_ids) == 196
    assert packs["xs_market_11"].applicable_asset_types == (
        "stock",
        "adr",
        "etf",
        "etp",
    )


def test_formula_direction_and_history_semantics_are_preserved() -> None:
    registry = load_factor_registry()
    qlib = [
        item
        for item in registry.definitions
        if item.namespace == "qlib_alpha158_no_vwap_v0_9_7"
    ]
    by_name = {item.display_name: item for item in qlib}
    xs = {
        item.display_name: item for item in registry.definitions if item.namespace == "xs"
    }

    assert len(qlib) == 157
    assert [item.display_name for item in qlib[:12]] == [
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
    ]
    assert by_name["ROC5"].source_formula == "Ref(C,5)/C"
    assert by_name["STD5"].raw_expression.args[0].params["ddof"] == 1
    assert xs["XS007_ST_REV_21"].score_transform is not None
    assert xs["XS007_ST_REV_21"].score_transform.op == "Neg"
    assert xs["XS013_LOW_BETA_FP"].history.required_history_sessions == 1262
    for definition_id in (
        "XS008_SAME_MONTH_5Y",
        "XS013_LOW_BETA_FP",
        "XS019_PRICE_DELAY_52W",
    ):
        fields = {
            node.params["field_key"]
            for node in walk_expression(xs[definition_id].raw_expression)
            if node.op == "Field"
        }
        assert "market_benchmark.close_adj" in fields
        assert "SPY.close_adj" not in fields
    assert xs["XS008_SAME_MONTH_5Y"].history.required_calendar_history == (
        "60 calendar months"
    )

    serialized = FACTOR_REGISTRY_PATH.read_text(encoding="utf-8")
    assert "earliest_materializable_date" not in serialized
    assert "available_on_2007_01_01" not in serialized
    assert "history_basis" not in serialized
    assert "shift_common_effective_start" not in serialized


def test_registry_rejects_unknown_operator_and_frequency_identity() -> None:
    document = load_factor_registry().model_dump(mode="json")
    broken = deepcopy(document)
    broken["definitions"][0]["raw_expression"]["op"] = "UnknownOperator"
    with pytest.raises(ValidationError, match="unknown operator"):
        FactorRegistry.model_validate(broken)

    broken = deepcopy(document)
    broken["materialization_contract"]["series_identity_fields"].append("frequency")
    with pytest.raises(ValidationError, match="Series identity fields"):
        FactorRegistry.model_validate(broken)


def test_factor_contract_has_no_redundant_counts_fingerprints_or_availability_claims() -> None:
    payload = json.loads(FACTOR_REGISTRY_PATH.read_text(encoding="utf-8"))
    registry = load_factor_registry()

    assert registry.governance.formula_usage == "usage_profile_neutral"
    assert registry.governance.data_availability_claims == "forbidden"
    assert registry.governance.definition_counts == "derived_not_attested"
    assert "count_attestation" not in payload
    assert "fingerprints" not in payload
    assert "fingerprint_policy" not in payload
    assert all("deployment_status" not in item["status"] for item in payload["definitions"])
    assert all(
        item["status"]["research_status"] != "research_only"
        for item in payload["definitions"]
    )
    assert len(registry.fingerprint) == 64


def test_factor_inputs_and_outputs_are_bound_to_the_data_contract() -> None:
    data_contract_path = Path("v0.24/catalogs/data_contracts.v0.24.0.json")
    factor_payload = json.loads(FACTOR_REGISTRY_PATH.read_text(encoding="utf-8"))
    data_contract = DataContractsCatalog.model_validate_json(
        data_contract_path.read_text(encoding="utf-8")
    )
    registry = load_factor_registry()
    datasets = {item.key: item for item in data_contract.datasets}

    for binding in registry.input_contract.input_bindings:
        assert binding.dataset_key in datasets
        assert binding.field_name in {
            field.name for field in datasets[binding.dataset_key].fields
        }

    assert registry.materialization_contract.output_datasets_by_axis == {
        "security_panel": "factor_value_daily",
        "reference_series": "factor_context_value_daily",
        "cross_section_context": "factor_context_value_daily",
    }
    assert registry.materialization_contract.usage_profiles == (
        "research_backtest",
        "production_current",
    )
    assert registry.materialization_contract.execution_grid == "daily_completed_sessions"
    assert registry.materialization_contract.decision_frequency_dependency == "forbidden"
    assert registry.materialization_contract.persistence_unit == (
        "one_factor_definition_series_per_revision"
    )
    assert registry.materialization_contract.series_identity_fields == (
        "usage_profile",
        "universe_definition_id",
        "factor_definition_id",
        "factor_definition_semantic_fingerprint",
    )
    assert registry.materialization_contract.revision_content_fields == (
        "factor_series_id",
        "parent_factor_series_revision_id",
        "asset_pool_revision_id",
        "data_binding_set_id",
        "quality_gate_id",
        "exact_dependency_dataset_revision_ids",
        "coverage_start",
        "coverage_end",
        "partition_payload_hashes",
        "lineage_fingerprint",
    )
    assert registry.materialization_contract.registry_fingerprint_role == (
        "release_lineage_only"
    )
    forbidden_series_identity = {
        "frequency",
        "factor_registry_fingerprint",
        "selected_definition_ids_and_expression_fingerprints",
        "feature_pack_key",
        "materialization_session_range",
        "maximum_relative_history_requirement",
    }
    assert not forbidden_series_identity.intersection(
        registry.materialization_contract.series_identity_fields
    )
    assert "revision_identity_fields" not in factor_payload["materialization_contract"]
    assert "partitioning" not in factor_payload["materialization_contract"]

    security_output = datasets["factor_value_daily"]
    context_output = datasets["factor_context_value_daily"]
    assert security_output.primary_key == (
        "factor_definition_id",
        "security_sid",
        "session_date",
    )
    assert context_output.primary_key == ("factor_definition_id", "session_date")
    assert {field.name for field in security_output.fields} == {
        "factor_definition_id",
        "security_sid",
        "session_date",
        "value",
        "missing_reason",
        "known_at",
    }
    assert {field.name for field in context_output.fields} == {
        "factor_definition_id",
        "session_date",
        "value",
        "missing_reason",
        "known_at",
    }


def test_operator_parameter_contract_rejects_inert_compatibility_switches() -> None:
    registry = load_factor_registry()
    operators = {item.operator_key: item for item in registry.operator_registry}
    nodes = tuple(
        node
        for definition in registry.definitions
        for root in (definition.raw_expression, definition.score_transform)
        if root is not None
        for node in walk_expression(root)
    )

    assert all(
        set(node.params)
        <= set(operators[node.op].required_params)
        | set(operators[node.op].optional_params)
        for node in nodes
    )
    assert all("compatibility" not in node.params for node in nodes)

    broken = registry.model_dump(mode="json")
    rolling_node = next(
        node
        for definition in broken["definitions"]
        for node in _walk_document_expression(definition["raw_expression"])
        if node["op"] == "TsMean"
    )
    rolling_node["params"]["compatibility"] = "qlib_v0_9_7"
    with pytest.raises(ValidationError, match="unknown parameters.*compatibility"):
        FactorRegistry.model_validate(broken)


def test_no_active_factor_contract_depends_on_retired_catalogs() -> None:
    root = Path(__file__).resolve().parents[2]
    retired = (
        "v0.23/catalogs/factor_library_manifest.v0.23.0.json",
        "v0.23/catalogs/feature_packs.v0.23.0.json",
        "v0.23/catalogs/factor_library_scope.v0.23.frozen.json",
        "v0.23/catalogs/performance_budgets.v0.23.0.json",
        "v0.22/catalogs/processing/legacy_parity.v0.22.2.json",
        "v0.23/catalogs/raw_inputs.v0.23.0.json",
    )
    assert all(not (root / item).exists() for item in retired)
    serialized = FACTOR_REGISTRY_PATH.read_text(encoding="utf-8")
    assert all(item not in serialized for item in retired)
    assert all(
        ".json" not in item.source_identity
        for item in load_factor_registry().definitions
    )
    assert not (root / "v0.24/registries/factors.json").exists()


def _walk_document_expression(node: dict[str, object]) -> tuple[dict[str, object], ...]:
    args = node["args"]
    assert isinstance(args, list)
    children: list[dict[str, object]] = []
    for arg in args:
        assert isinstance(arg, dict)
        children.extend(_walk_document_expression(arg))
    return (node, *children)


def test_checked_in_registry_is_canonical_and_build_check_passes() -> None:
    checked_in = FactorRegistry.model_validate(
        json.loads(FACTOR_REGISTRY_PATH.read_text(encoding="utf-8"))
    )
    assert checked_in == load_factor_registry()
    subprocess.run(
        [sys.executable, "scripts/build_v024_factor_registry.py", "--check"],
        check=True,
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
    )
