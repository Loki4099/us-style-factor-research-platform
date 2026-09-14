from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from style_rotation.catalog.strategy_framework import (
    FrameworkExperimentSelection,
    validate_output_subjects,
)
from style_rotation.config.contract_release import load_contract_release


def experiment():
    chain = {
        "sources": [
            {
                "source_key": "index_data",
                "source_kind": "ohlcv",
                "activation_channel": "research_cn_etf_style9_plus_star1",
                "dataset_role": "market_daily_bar",
                "selection": {"mode": "subset", "subject_keys": ["cn:xshg:510300"]},
            }
        ],
        "factors": [
            {
                "signal_key": "risk_signal",
                "source_key": "index_data",
                "definition_id": "core.normalized_atr.w20",
                "transforms": [],
            }
        ],
        "model": {
            "family_key": "single_signal_identity",
            "ordered_signal_keys": ["risk_signal"],
            "parameter_preset_key": None,
            "training_preset_key": None,
            "target_key": None,
        },
        "output": {"method": "single_subject", "axis": "portfolio_scalar"},
    }
    return {
        "schema_version": "v0.25.framework_experiment.v1",
        "investment": {
            "activation_channel": "research_cn_etf_industry6",
            "selection": {"mode": "all_pool", "subject_keys": []},
        },
        "branches": [
            {
                "framework": "timing",
                "signals": chain,
                "frequencies": ["monthly", "daily", "weekly"],
                "triggered_target_exposure_percent": "30",
                "neutral_target_exposure_percent": 100,
                "rule": {
                    "method": "expanding_percentile_hysteresis",
                    "minimum_reference_observations": 252,
                    "entry_percentile": "0.8",
                    "exit_percentile": "0.6",
                    "risk_map": 1,
                    "first_ready_policy": "neutral",
                    "reference_frequency": "daily",
                    "reference_policy": "finite_observations_strictly_before_current",
                    "percentile_tie_policy": "historical_less_than_or_equal",
                    "pre_ready_state": "neutral",
                    "post_ready_missing_state": "carry_last_valid",
                },
            }
        ],
        "execution": {
            "composition": "latest_base_target_times_exposure",
            "independent_timing_base": "equal_weight_eligible_investments_at_decision",
            "simultaneous_update": "apply_both_then_net_once",
            "execution": "next_legal_investment_session_open",
            "cash": "zero_return_no_leverage",
        },
    }


def combined():
    doc = experiment()
    chain = deepcopy(doc["branches"][0]["signals"])
    chain["output"] = {"method": "same_security_identity", "axis": "investment_security"}
    chain["sources"][0]["activation_channel"] = "research_cn_etf_industry6"
    chain["sources"][0]["selection"] = {"mode": "all_pool", "subject_keys": []}
    doc["branches"].append(
        {
            "framework": "cross_sectional",
            "signals": chain,
            "frequencies": ["weekly", "monthly", "daily"],
            "top_k": 3,
            "allocation": "equal_weight_selected",
        }
    )
    return doc


def test_independent_timing_has_explicit_different_source_and_investment():
    plan = FrameworkExperimentSelection.model_validate(experiment())
    assert (
        plan.investment.activation_channel != plan.branches[0].signals.sources[0].activation_channel
    )
    assert plan.frequency_pairs() == ((None, "daily"), (None, "weekly"), (None, "monthly"))
    assert FrameworkExperimentSelection.model_validate_json(plan.model_dump_json()) == plan


def test_cartesian_grid_is_complete_and_order_independent():
    doc = combined()
    plan = FrameworkExperimentSelection.model_validate(doc)
    assert len(plan.frequency_pairs()) == 9
    assert len(set(plan.frequency_pairs())) == 9
    doc["branches"].reverse()
    for branch in doc["branches"]:
        branch["frequencies"].reverse()
    assert (
        FrameworkExperimentSelection.model_validate(doc).frequency_pairs() == plan.frequency_pairs()
    )
    doc["branches"] = [b for b in doc["branches"] if b["framework"] == "cross_sectional"]
    assert FrameworkExperimentSelection.model_validate(doc).frequency_pairs() == (
        ("daily", None),
        ("weekly", None),
        ("monthly", None),
    )


@pytest.mark.parametrize("bad", [-1, 101, "NaN", "Infinity", "-Infinity"])
def test_exposure_rejects_out_of_range_and_nonfinite(bad):
    doc = experiment()
    doc["branches"][0]["triggered_target_exposure_percent"] = bad
    with pytest.raises(ValidationError):
        FrameworkExperimentSelection.model_validate(doc)


@pytest.mark.parametrize("bad", [0, -1, True, 1.5, "3"])
def test_k_requires_actual_positive_integer(bad):
    doc = combined()
    doc["branches"][1]["top_k"] = bad
    with pytest.raises(ValidationError):
        FrameworkExperimentSelection.model_validate(doc)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda d: d["branches"].clear(),
        lambda d: d["branches"].append(deepcopy(d["branches"][0])),
        lambda d: d["branches"][0]["signals"].pop("sources"),
        lambda d: d["branches"][0]["signals"]["sources"].clear(),
        lambda d: d["branches"][0]["signals"]["factors"][0].update(source_key="unknown"),
        lambda d: d["branches"][0]["signals"]["model"].update(ordered_signal_keys=["unknown"]),
        lambda d: d["branches"][0].update(frequencies=["daily", "daily"]),
        lambda d: d["branches"][0].update(frequencies=["hourly"]),
        lambda d: d["branches"][0].update(frequencies=[]),
        lambda d: d["branches"][0]["rule"].update(exit_percentile="0.9"),
        lambda d: d["branches"][0]["rule"].update(risk_map=0),
        lambda d: d.update(active_editor="timing"),
        lambda d: d["investment"]["selection"].update(subject_keys=["cn:xshg:510300"]),
        lambda d: d["branches"][0]["signals"]["sources"][0].update(source_kind="news"),
        lambda d: d["branches"][0]["signals"].update(
            output={"method": "same_security_identity", "axis": "investment_security"}
        ),
    ],
)
def test_invalid_drafts_fail_closed(mutation):
    doc = experiment()
    mutation(doc)
    with pytest.raises(ValidationError):
        FrameworkExperimentSelection.model_validate(doc)


def test_mapping_requires_complete_investment_coverage_and_existing_source_scores():
    doc = combined()
    chain = doc["branches"][1]["signals"]
    chain["output"] = {
        "method": "explicit_security_mapping",
        "axis": "investment_security",
        "mappings": [{"source_subject_key": "source_a", "investment_security_key": "investment_b"}],
    }
    output = FrameworkExperimentSelection.model_validate(doc).branches[1].signals.output
    validate_output_subjects(
        output,
        scored_subject_keys=frozenset({"source_a"}),
        eligible_investment_keys=frozenset({"investment_b"}),
    )
    with pytest.raises(ValueError, match="coverage"):
        validate_output_subjects(
            output,
            scored_subject_keys=frozenset({"source_a"}),
            eligible_investment_keys=frozenset({"investment_c"}),
        )
    with pytest.raises(ValueError, match="source_score_missing"):
        validate_output_subjects(
            output,
            scored_subject_keys=frozenset({"source_c"}),
            eligible_investment_keys=frozenset({"investment_b"}),
        )


def test_multiple_subjects_cannot_silently_become_scalar():
    doc = experiment()
    plan = FrameworkExperimentSelection.model_validate(doc)
    with pytest.raises(ValueError, match="exactly_one"):
        validate_output_subjects(
            plan.branches[0].signals.output,
            scored_subject_keys=frozenset({"a", "b"}),
            eligible_investment_keys=frozenset({"c"}),
        )
    doc["branches"][0]["signals"]["output"]["method"] = "equal_weight_subject_mean"
    output = FrameworkExperimentSelection.model_validate(doc).branches[0].signals.output
    validate_output_subjects(
        output, scored_subject_keys=frozenset({"a", "b"}), eligible_investment_keys=frozenset({"c"})
    )


def test_current_five_component_release_still_valid():
    root = Path(__file__).resolve().parents[2]
    for version in ("v0.24", "v0.25"):
        assert (
            len(
                load_contract_release(
                    root / version / f"contract_release.{version}.0.json"
                ).components
            )
            == 5
        )


def test_mapping_can_retain_an_investment_temporarily_outside_eligible_population():
    doc = combined()
    doc["branches"][1]["signals"]["output"] = {
        "method": "explicit_security_mapping",
        "axis": "investment_security",
        "mappings": [
            {"source_subject_key": "source_a", "investment_security_key": "investment_a"},
            {"source_subject_key": "source_b", "investment_security_key": "investment_b"},
        ],
    }
    output = FrameworkExperimentSelection.model_validate(doc).branches[1].signals.output
    validate_output_subjects(
        output,
        scored_subject_keys=frozenset({"source_a", "source_b"}),
        eligible_investment_keys=frozenset({"investment_a"}),
    )


def test_identity_output_cannot_use_index_score_as_unrelated_stock_scores():
    output = FrameworkExperimentSelection.model_validate(combined()).branches[1].signals.output
    with pytest.raises(ValueError, match="coverage_missing"):
        validate_output_subjects(
            output,
            scored_subject_keys=frozenset({"index"}),
            eligible_investment_keys=frozenset({"stock"}),
        )
