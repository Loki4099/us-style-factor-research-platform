from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
from style_rotation.data.asset_pool import AssetPoolValuationViews
from style_rotation.experiment.framework_inputs import FrameworkInputError, FrameworkInputResolver
from style_rotation.experiment.run_context import RunContextService
from style_rotation.factor.materialization import FactorMaterializationService, load_factor_dataset
from style_rotation.signal.alignment import SignalAlignmentError, align_signal_to_decisions
from style_rotation.signal.materialization import SignalMaterializationService, load_signal_rows
from tests.unit.test_v024_factor_materialization import ROOT, _inputs, _pool, _Publisher, _window
from tests.unit.test_v025_strategy_framework_contract import experiment


class Boundary:
    def __init__(self):
        self.pool = _pool()
        self.inputs = _inputs()
        self.requests = []

    def resolve(self, *, profile, activation_channel, asset_pool_revision_id=None):
        self.requests.append((activation_channel, asset_pool_revision_id))
        if activation_channel not in ("research_fixture", "research_source"):
            raise LookupError("unknown source")
        pool = replace(self.pool, activation_channel=activation_channel)
        assert profile == pool.profile
        assert asset_pool_revision_id in (None, pool.asset_pool_revision_id)
        return pool

    def load_dataset(self, pool, *, role, **kwargs):
        return self.inputs.frame(role)

    def load_valuation_views(self, pool, **kwargs):
        frame = self.inputs.frame("valuation_market")
        return AssetPoolValuationViews(frame, frame.copy())


def draft():
    doc = experiment()
    doc["investment"] = {
        "activation_channel": "research_fixture",
        "selection": {"mode": "subset", "subject_keys": ["fixture-1"]},
    }
    chain = doc["branches"][0]["signals"]
    chain["sources"][0].update(
        activation_channel="research_source",
        dataset_role="valuation_market",
        selection={"mode": "subset", "subject_keys": ["fixture-0"]},
    )
    chain["factors"][0]["definition_id"] = "core.total_return.w5"
    return doc


def resolver(tmp_path):
    boundary = Boundary()
    contexts = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    return boundary, FrameworkInputResolver(boundary, contexts)


def test_different_investment_and_source_use_original_factor_pipeline(tmp_path, monkeypatch):
    boundary, service = resolver(tmp_path)
    resolved = service.resolve(
        FrameworkExperimentSelection.model_validate(draft()), window=_window()
    )
    source = resolved.branches[0].sources[0]
    assert set(source.context.available_security_sids).isdisjoint(
        resolved.investment.available_security_sids
    )
    assert source.context.activation_channel == "research_source"
    assert resolved.branches[0].target_context is resolved.investment
    factors = FactorMaterializationService(_Publisher(), factor_root=tmp_path / "factors")
    signals = SignalMaterializationService(cache_root=tmp_path / "signals")
    first = service.materialize(resolved, factors=factors, signals=signals)[0]

    def forbidden(*args, **kwargs):
        pytest.fail("factor hit must not request any input role")

    monkeypatch.setattr(service._contexts, "_load_input_role", forbidden)
    second = service.materialize(resolved, factors=factors, signals=signals)[0]
    assert first.signals.dataset_id == second.signals.dataset_id
    assert second.signals.reused
    rows = load_signal_rows(first.signals, axis="security_panel")
    assert set(rows.security_sid.astype(str)) == {str(source.context.available_security_sids[0])}
    raw = load_factor_dataset(first.factors, "factor_value_daily")
    assert rows.value.notna().any()
    pd.testing.assert_series_equal(
        rows.value.reset_index(drop=True), raw.value.reset_index(drop=True), check_names=False
    )


def test_same_channel_is_pinned_once_without_defaulting_source(tmp_path):
    boundary, service = resolver(tmp_path)
    doc = draft()
    doc["branches"][0]["signals"]["sources"][0]["activation_channel"] = "research_fixture"
    service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())
    assert len([r for r in boundary.requests if r[1] is None]) == 1
    doc["branches"][0]["signals"]["sources"][0]["activation_channel"] = "unknown_source"
    with pytest.raises(LookupError):
        service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())


@pytest.mark.parametrize(
    "field,value,error",
    [
        ("dataset_role", "market_daily_bar", "valuation_market_role"),
        ("selection", {"mode": "subset", "subject_keys": ["absent"]}, "subject_unavailable"),
    ],
)
def test_invalid_source_does_not_fall_back(tmp_path, field, value, error):
    _, service = resolver(tmp_path)
    doc = draft()
    doc["branches"][0]["signals"]["sources"][0][field] = value
    with pytest.raises(FrameworkInputError, match=error):
        service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())


@pytest.mark.parametrize(
    "definition,error",
    [
        ("missing.factor", "unknown_factor"),
        ("context.SPY_RET_126", "explicit_security_panel"),
    ],
)
def test_factor_source_contract_is_checked(tmp_path, definition, error):
    _, service = resolver(tmp_path)
    doc = draft()
    doc["branches"][0]["signals"]["factors"][0]["definition_id"] = definition
    with pytest.raises(FrameworkInputError, match=error):
        service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())


def test_source_change_does_not_change_investment_context(tmp_path):
    _, service = resolver(tmp_path)
    doc = draft()
    first = service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())
    doc["branches"][0]["signals"]["sources"][0]["selection"]["subject_keys"] = ["fixture-1"]
    second = service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())
    assert first.investment.run_context_id == second.investment.run_context_id
    assert first.branches[0].fingerprint != second.branches[0].fingerprint


def rows():
    return pd.DataFrame(
        {
            "security_sid": ["spy", "spy"],
            "session_date": ["2026-09-10", "2026-09-11"],
            "known_at": ["2026-09-10T20:00:00Z", "2026-09-11T20:00:00Z"],
            "value": [1.0, 2.0],
            "missing_reason": [None, None],
        }
    )


def decisions():
    return pd.DataFrame(
        {
            "decision_id": ["cn_close", "us_close", "later"],
            "cutoff_at": ["2026-09-11T07:00:00Z", "2026-09-11T20:00:00Z", "2026-09-15T07:00:00Z"],
        }
    )


def test_cross_market_uses_available_time_and_enforces_staleness():
    source = rows()
    unchanged = deepcopy(source)
    result = align_signal_to_decisions(
        source, decisions(), subject_sids=("spy",), maximum_age=timedelta(days=2)
    )
    assert result.value.iloc[:2].tolist() == [1.0, 2.0]
    assert pd.isna(result.value.iloc[2])
    assert result.missing_reason.iloc[2] == "source_stale"
    pd.testing.assert_frame_equal(source, unchanged)


def test_missing_latest_observation_cannot_be_replaced_with_older_valid_value():
    source = rows()
    source.loc[1, ["value", "missing_reason"]] = [float("nan"), "source_gap"]
    result = align_signal_to_decisions(
        source, decisions(), subject_sids=("spy", "missing"), maximum_age=timedelta(days=7)
    )
    assert pd.isna(result.loc[result.decision_id == "us_close", "value"]).all()
    assert set(result.loc[result.security_sid == "missing", "missing_reason"]) == {
        "source_not_yet_available"
    }


@pytest.mark.parametrize(
    "mutation",
    [
        lambda frame: frame.assign(known_at=["2026-09-10", "2026-09-11"]),
        lambda frame: frame.assign(known_at=["2026-09-12T20:00:00Z", "2026-09-11T20:00:00Z"]),
        lambda frame: pd.concat([frame, frame.iloc[:1]]),
    ],
)
def test_ambiguous_time_or_revision_is_rejected(mutation):
    with pytest.raises(SignalAlignmentError):
        align_signal_to_decisions(
            mutation(rows()), decisions(), subject_sids=("spy",), maximum_age=timedelta(days=2)
        )


def test_changing_timing_input_preserves_cross_sectional_identity(tmp_path):
    _, service = resolver(tmp_path)
    doc = draft()
    chain = deepcopy(doc["branches"][0]["signals"])
    chain["sources"][0]["selection"]["subject_keys"] = ["fixture-1"]
    chain["output"] = {"method": "same_security_identity", "axis": "investment_security"}
    doc["branches"].append(
        {
            "framework": "cross_sectional",
            "signals": chain,
            "frequencies": ["weekly"],
            "top_k": 1,
            "allocation": "equal_weight_selected",
        }
    )
    first = service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())
    doc["branches"][0]["signals"]["factors"][0]["definition_id"] = "core.total_return.w20"
    second = service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())
    assert first.branches[0].framework == "cross_sectional"
    assert first.branches[0].fingerprint == second.branches[0].fingerprint
    assert first.branches[1].fingerprint != second.branches[1].fingerprint


def test_equal_inputs_in_two_branches_share_materialization(tmp_path):
    _, service = resolver(tmp_path)
    doc = draft()
    doc["investment"]["selection"]["subject_keys"] = ["fixture-0"]
    chain = deepcopy(doc["branches"][0]["signals"])
    chain["output"] = {"method": "same_security_identity", "axis": "investment_security"}
    doc["branches"].append(
        {
            "framework": "cross_sectional",
            "signals": chain,
            "frequencies": ["weekly"],
            "top_k": 1,
            "allocation": "equal_weight_selected",
        }
    )
    resolved = service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())
    results = service.materialize(
        resolved,
        factors=FactorMaterializationService(_Publisher(), factor_root=tmp_path / "factors"),
        signals=SignalMaterializationService(cache_root=tmp_path / "signals"),
    )
    assert len(results) == 2
    assert results[0].factors is results[1].factors
    assert results[0].signals is results[1].signals


def test_aligned_model_features_verify_materialized_context(tmp_path):
    from style_rotation.experiment.framework_inputs import align_framework_features

    _, service = resolver(tmp_path)
    resolved = service.resolve(
        FrameworkExperimentSelection.model_validate(draft()), window=_window()
    )
    materialized = service.materialize(
        resolved,
        factors=FactorMaterializationService(_Publisher(), factor_root=tmp_path / "factors"),
        signals=SignalMaterializationService(cache_root=tmp_path / "signals"),
    )
    cutoffs = pd.DataFrame({"decision_id": ["decision"], "cutoff_at": ["2007-01-09T22:00:00Z"]})
    aligned = align_framework_features(
        resolved, materialized, decisions=cutoffs, maximum_age=timedelta(days=3)
    )
    frame = aligned[("timing", "risk_signal")]
    assert frame.value.notna().all()
    assert (frame.known_at <= frame.cutoff_at).all()
    wrong = replace(
        materialized[0], factors=replace(materialized[0].factors, context=resolved.investment)
    )
    with pytest.raises(FrameworkInputError, match="context_mismatch"):
        align_framework_features(
            resolved, (wrong,), decisions=cutoffs, maximum_age=timedelta(days=3)
        )
    with pytest.raises(FrameworkInputError, match="sources_do_not_match"):
        align_framework_features(resolved, (), decisions=cutoffs, maximum_age=timedelta(days=3))


def test_model_training_axes_checked_before_any_materialization(tmp_path):
    from style_rotation.model.runtime import ModelRuntimeError

    _, service = resolver(tmp_path)
    doc = draft()
    doc["branches"][0]["signals"]["model"]["target_key"] = "forward_rank_h5"
    with pytest.raises(ModelRuntimeError, match="training_axes"):
        service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())


@pytest.mark.parametrize("framework", ["timing", "cross_sectional"])
def test_hierarchical_model_restores_catalog_dimensions_in_signal_order(tmp_path, framework):
    from style_rotation.model.runtime import aggregate_deterministic_features

    _, service = resolver(tmp_path)
    doc = draft()
    branch = doc["branches"][0]
    if framework == "cross_sectional":
        branch = {
            "framework": framework,
            "signals": branch["signals"],
            "frequencies": ["weekly"],
            "top_k": 1,
            "allocation": "equal_weight_selected",
        }
        branch["signals"]["output"] = {
            "method": "explicit_security_mapping",
            "axis": "investment_security",
            "mappings": [
                {
                    "source_subject_key": "fixture-0",
                    "investment_security_key": "fixture-1",
                }
            ],
        }
        doc["branches"] = [branch]
    chain = branch["signals"]
    source = chain["sources"][0]["source_key"]
    chain["factors"] = [
        {"signal_key": key, "source_key": source, "definition_id": definition, "transforms": []}
        for key, definition in (
            ("fast", "core.total_return.w5"),
            ("medium", "core.total_return.w20"),
            ("slow", "core.total_return.w60"),
            ("risk", "core.realized_volatility.w60"),
        )
    ]
    chain["model"].update(
        family_key="hierarchical_weighted_mean",
        ordered_signal_keys=["risk", "slow", "fast", "medium"],
    )
    resolved = service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())
    request = resolved.branches[0].model_request
    assert request.dimension_keys == ("risk", "trend_momentum", "trend_momentum", "trend_momentum")
    # Risk=9 and momentum mean=(5+1+3)/3=3: each dimension has half the weight.
    matrix = np.array([[9.0, 5.0, 1.0, 3.0], [9.0, np.nan, 1.0, 3.0]])
    scores = aggregate_deterministic_features(matrix, request)
    assert scores[0] == pytest.approx(6.0)
    assert np.isnan(scores[1])  # Preserve missing-input semantics; never silently drop a factor.
    chain["model"]["family_key"] = "flat_equal_weight_mean"
    flat = service.resolve(
        FrameworkExperimentSelection.model_validate(doc), window=_window()
    ).branches[0]
    assert flat.model_request.dimension_keys == ()
    assert aggregate_deterministic_features(matrix, flat.model_request)[0] == pytest.approx(4.5)
    assert flat.fingerprint != resolved.branches[0].fingerprint


def test_hierarchical_taxonomy_changes_invalidate_model_and_branch_identity(tmp_path, monkeypatch):
    from style_rotation.experiment import framework_inputs

    _, service = resolver(tmp_path)
    doc = draft()
    chain = doc["branches"][0]["signals"]
    chain["model"]["family_key"] = "hierarchical_weighted_mean"
    second_factor = dict(
        chain["factors"][0], signal_key="another", definition_id="core.total_return.w20"
    )
    chain["factors"].append(second_factor)
    chain["model"]["ordered_signal_keys"].append("another")
    first = service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())
    taxonomy = framework_inputs.research_taxonomy
    monkeypatch.setattr(
        framework_inputs,
        "research_taxonomy",
        lambda definition: taxonomy(definition).model_copy(
            update={"primary_dimension_key": "risk"}
        ),
    )
    second = service.resolve(FrameworkExperimentSelection.model_validate(doc), window=_window())
    assert (
        first.branches[0].model_request.model_member_id
        != second.branches[0].model_request.model_member_id
    )
    assert first.branches[0].fingerprint != second.branches[0].fingerprint
