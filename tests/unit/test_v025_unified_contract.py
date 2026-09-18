import hashlib
import json
import shutil
from copy import deepcopy
from datetime import date
from pathlib import Path

import pytest

from style_rotation.config.candidate_gate import historical_deployment, validate_baseline
from style_rotation.config.contract_release import load_contract_release
from style_rotation.config.runtime_release import RuntimeContractRelease
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.schedule import _sample_decisions, schedule_period_is_complete

ROOT = Path(__file__).resolve().parents[2]


def documents(version):
    root = ROOT / version
    manifest = load_contract_release(root / f"contract_release.{version}.0.json")
    return {c.kind: json.loads((root / c.path).read_bytes()) for c in manifest.components}


def test_v024_core_capabilities_remain_in_single_v025_contract():
    old, new = documents("v0.24"), documents("v0.25")
    for key in (
        "market_execution_environments",
        "backtest_policy",
        "result_evaluation",
        "models",
        "model_parameter_presets",
        "training_presets",
        "fold_policies",
        "targets",
        "run_pipeline",
        "experiment_retention",
    ):
        assert new["research_methods"][key] == old["research_methods"][key], key
    for key in (
        "canonical_price_policy",
        "missing_reason_policy",
        "dataset_revision_envelope_policy",
        "storage_retention_policy",
    ):
        assert new["data_contracts"][key] == old["data_contracts"][key], key
    for key in (
        "identity",
        "runtime_identity_policy",
        "research_evidence",
        "recommendation",
        "retention",
        "failure_policy",
    ):
        assert new["products"][key] == old["products"][key], key
    assert new["assets"]["entities"] == old["assets"]["entities"]
    for component, key, identity in (
        ("data_contracts", "datasets", "key"),
        ("factors", "definitions", "definition_id"),
    ):
        previous = {r[identity]: r for r in old[component][key]}
        current = {r[identity]: r for r in new[component][key]}
        for k, row in previous.items():
            if component == "data_contracts" and k == "strategy_target":
                # v0.25 already adds timing lineage to this one existing dataset.
                for field in row:
                    if field not in {"fields", "input_datasets", "row_constraints"}:
                        assert current[k][field] == row[field]
                old_fields = {f["name"]: f for f in row["fields"]}
                new_fields = {f["name"]: f for f in current[k]["fields"]}
                assert all(new_fields[name] == f for name, f in old_fields.items())
                assert set(row["input_datasets"]) <= set(current[k]["input_datasets"])
            else:
                assert current[k] == row, (component, k)

    assert {s["schedule_key"] for s in new["research_methods"]["decision_schedules"]} == {
        "daily",
        "weekly",
        "monthly",
    }


@pytest.mark.parametrize(
    "mutation,reason",
    [
        ("buffer", "framework_buffer_basis_policy_differs"),
        ("schema", "framework_selection_schema_differs"),
        ("missing_input", "framework_role_lineage_policy"),
        ("product_frequency", "framework_product_frequency_policy"),
    ],
)
def test_rehashed_semantic_drift_is_rejected(tmp_path, mutation, reason):
    folder = tmp_path / "v0.25"
    shutil.copytree(ROOT / "v0.25", folder)
    manifest_path = folder / "contract_release.v0.25.0.json"
    manifest = json.loads(manifest_path.read_bytes())
    kind = {
        "buffer": "data_contracts",
        "schema": "research_methods",
        "missing_input": "assets",
        "product_frequency": "products",
    }[mutation]
    component = next(c for c in manifest["components"] if c["kind"] == kind)
    path = folder / component["path"]
    document = json.loads(path.read_bytes())
    if mutation == "buffer":
        target = next(d for d in document["datasets"] if d["key"] == "strategy_target")
        target["row_constraints"] = [
            "selection_buffer_uses_actual_pretrade_holdings_not_prior_target_intent"
            if c.startswith("selection_buffer_uses_") else c
            for c in target["row_constraints"]
        ]
    elif mutation == "schema":
        document["framework_runtime"]["selection_schema"]["$defs"]["CrossSectionalBranch"][
            "properties"
        ]["top_k"]["exclusiveMinimum"] = -1
    elif mutation == "missing_input":
        del document["framework_inputs"]
    else:
        document["deployment"]["schedule_source"] = "research_methods_decision_schedule"
    path.write_text(json.dumps(document), encoding="utf-8")
    component["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match=reason):
        load_contract_release(manifest_path)


def test_historical_evidence_cannot_be_rewritten(tmp_path):
    assert (
        historical_deployment(ROOT)["release_sha256"]
        != hashlib.sha256((ROOT / "v0.25/contract_release.v0.25.0.json").read_bytes()).hexdigest()
    )
    target = tmp_path / "reports/v0.25"
    target.mkdir(parents=True)
    for name in ("deployment-products.json", "deployment-daily.json"):
        shutil.copyfile(ROOT / "reports/v0.25" / name, target / name)
    (target / "deployment-products.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="historical_report_bytes_changed"):
        historical_deployment(tmp_path)


def test_current_database_attestation_must_match_current_contract():
    path = ROOT / "v0.25/contract_release.v0.25.0.json"
    release = RuntimeContractRelease(
        path, load_contract_release(path), hashlib.sha256(path.read_bytes()).hexdigest()
    )
    row = dict(
        release_key="MigratoryBird-v0.25",
        system_version="0.25.0",
        alembic_revision="v025_p1_candidate_001",
        contract_release_sha256=release.sha256,
    )
    row["baseline_fingerprint"] = sha256_hexdigest(row)
    validate_baseline(row, release)
    bad = deepcopy(row)
    bad["contract_release_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="database_contract_attestation_differs"):
        validate_baseline(bad, release)
    row["baseline_fingerprint"] = "0" * 64
    with pytest.raises(ValueError, match="database_contract_attestation_differs"):
        validate_baseline(row, release)


def test_daily_schedule_does_not_collapse_to_monthly():
    days = (date(2026, 9, 14), date(2026, 9, 15), date(2026, 9, 16))
    assert _sample_decisions(days, schedule_key="daily") == days
    assert schedule_period_is_complete(days[0], next_session=days[1], schedule_key="daily")
    assert not schedule_period_is_complete(days[0], next_session=days[1], schedule_key="weekly")
