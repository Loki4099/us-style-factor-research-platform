from __future__ import annotations

import hashlib
import json
from pathlib import Path

from style_rotation.catalog.research_methods import load_research_method_registry

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "reports" / "v0.24" / "wp5-engine-baseline.v0.24.json"
CASES = ROOT / "tests" / "fixtures" / "v024" / "wp5_correctness_cases.v0.24.json"
METHODS = ROOT / "v0.24" / "registries" / "research_methods.v0.24.0.json"
DATA_CONTRACTS = ROOT / "v0.24" / "catalogs" / "data_contracts.v0.24.0.json"
DATA_ACCEPTANCE = (
    ROOT / "reports" / "v0.24" / "wp5-contract-data-acceptance.v0.24.json"
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_wp5_performance_baseline_is_bound_to_immutable_source_evidence() -> None:
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))

    for key in ("full_engine_baseline", "all_model_fixture_baseline"):
        evidence = baseline[key]
        source = ROOT / evidence["source_path"]
        assert source.stat().st_size == evidence["source_byte_count"]
        assert _sha256(source) == evidence["source_sha256"]

    cold = baseline["full_engine_baseline"]["cold_run"]
    assert sum(
        cold["stage_seconds"][name]
        for name in ("build_strategy_targets", "simulate_backtest", "evaluate_results")
    ) == cold["strategy_backtest_evaluation_seconds"]
    assert baseline["acceptance_policy"]["correctness_and_identity_gates"] == (
        "mandatory_no_waiver_for_performance"
    )


def test_wp5_correctness_case_inventory_and_contract_semantics_are_frozen() -> None:
    cases = json.loads(CASES.read_text(encoding="utf-8"))
    assert [item["case_key"] for item in cases["cases"]] == [
        "label_crosses_membership_exit",
        "boundary_tie_positions_are_consumed",
        "half_k_buffer_uses_actual_holdings",
        "result_path_starts_at_one",
        "sharpe_uses_reserve_intervals",
        "final_run_identity_is_late_bound",
        "failed_branch_preserves_independent_siblings",
    ]

    registry = load_research_method_registry(METHODS)
    assert all(
        target.observation_cohort_rule == "eligibility_is_frozen_at_observation_session"
        for target in registry.targets
    )
    assert registry.backtest_policy.strategy_target_consumption_rule == (
        "consume_declared_positions_slot_shares_and_candidate_priority_without_top_k_reselection"
    )
    assert registry.backtest_policy.result_path_initialization == (
        "emit_decision_close_baseline_row_at_wealth_one_before_first_execution"
    )
    assert registry.result_evaluation.risk_free_interval_rule == (
        "latest_dgs3mo_available_at_interval_start_with_act_365_simple_accrual"
    )
    assert registry.run_pipeline.stage_failure_policy == (
        "continue_independent_siblings_block_descendants_and_mark_task_incomplete"
    )

    data_contracts = json.loads(DATA_CONTRACTS.read_text(encoding="utf-8"))
    datasets = {item["key"]: item for item in data_contracts["datasets"]}
    target = datasets["strategy_target"]
    target_fields = {item["name"] for item in target["fields"]}
    assert target["primary_key"] == [
        "strategy_target_id",
        "decision_session",
        "security_sid",
    ]
    assert {"strategy_target_id", "decision_schedule_id"} <= target_fields
    assert "experiment_run_id" not in target_fields
    assert "strategy_target_id" in {
        item["name"] for item in datasets["backtest_result"]["fields"]
    }


def test_wp5_contract_change_preserves_the_accepted_v024_data_baseline() -> None:
    acceptance = json.loads(DATA_ACCEPTANCE.read_text(encoding="utf-8"))

    assert acceptance["status"] == "passed"
    assert acceptance["release_key"] == "MigratoryBird-v0.24"
    assert len(acceptance["pools"]) == 4
    assert set(acceptance["assertions"].values()) <= {"passed", "not_used"}
    assert acceptance["assertions"]["authoritative_contract_release"] == "passed"
    assert acceptance["assertions"]["exact_revision_lineage_and_payload_hashes"] == (
        "passed"
    )
