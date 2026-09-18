from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from style_rotation.catalog.research_contract_types import (
    ExpandingPercentileTimingRuleSeed,
    MarketTimingInputBindingSeed,
    ScalarRiskOverlayRuleSeed,
)
from style_rotation.factor.expression_runtime import ExpressionRuntime
from style_rotation.factor.library_contracts import FactorRegistry, walk_expression
from style_rotation.strategy.market_timing import (
    ExpandingPercentileStateMachine,
    TimingCheckpoint,
    TimingObservation,
    build_timing_target_decisions,
    compose_scalar_target,
)

ROOT = Path(__file__).resolve().parents[2]


def rule(**changes: object) -> ExpandingPercentileTimingRuleSeed:
    values: dict[str, object] = dict(
        rule_type="expanding_percentile_hysteresis",
        minimum_reference_observations=5,
        entry_percentile="0.800000000000000000",
        exit_percentile="0.600000000000000000",
        risk_map=1,
        percentile_tie_policy="historical_less_than_or_equal",
        reference_policy="finite_observations_strictly_before_current",
        first_ready_policy="neutral",
        pre_ready_state="neutral",
        post_ready_missing_state="carry_last_valid",
        observation_frequency="daily",
        activation="next_session",
    )
    values.update(changes)
    return ExpandingPercentileTimingRuleSeed.model_validate(values)


def binding() -> MarketTimingInputBindingSeed:
    return MarketTimingInputBindingSeed(
        scope="MARKET",
        factor_definition_id="core.normalized_atr.w20",
        anchor_security="test:asset",
        factor_series_revision_id="immutable:test",
    )


def observation(day: int, value: float | None) -> TimingObservation:
    session = date(2020, 1, 1) + timedelta(days=day)
    close = datetime.combine(session, datetime.min.time(), tzinfo=UTC) + timedelta(hours=15)
    return TimingObservation(
        session_date=session,
        known_at=close,
        decision_cutoff=close,
        raw_value=value,
    )


def test_candidate_factors_preserve_all_existing_definitions_and_have_no_asset_binding() -> None:
    candidate = FactorRegistry.model_validate_json(
        (ROOT / "v0.25/registries/factors.v0.25.0.json").read_text(encoding="utf-8")
    )
    old = FactorRegistry.model_validate_json(
        (ROOT / "v0.24/registries/factors.v0.24.0.json").read_bytes()
    )
    definitions = {d.definition_id: d for d in candidate.definitions}
    assert len(definitions) == len(old.definitions) + 2
    for original in old.definitions:
        assert definitions[original.definition_id] == original
    for key in ("core.normalized_atr.w20", "core.realized_volatility.w126"):
        definition = definitions[key]
        assert definition.applicable_asset_types == ("stock", "adr", "etf", "etp")
        assert definition.entity_axis == "security_panel"
        assert definition.direction == "neutral"
        fields = {
            n.params["field_key"]
            for n in walk_expression(definition.raw_expression)
            if n.op == "Field"
        }
        assert fields <= {"close_adj", "high_adj", "low_adj"}
        assert "510300" not in definition.model_dump_json()


def test_risk_factors_use_each_assets_own_prices_and_match_independent_oracle() -> None:
    registry = FactorRegistry.model_validate_json(
        (ROOT / "v0.25/registries/factors.v0.25.0.json").read_text(encoding="utf-8")
    )
    definitions = tuple(
        d
        for d in registry.definitions
        if d.definition_id
        in {
            "core.normalized_atr.w20",
            "core.realized_volatility.w126",
        }
    )
    dates = pd.date_range("2020-01-01", periods=160)
    rng = np.random.default_rng(41)
    inputs: dict[str, pd.Series] = {}
    for field in ("close_adj", "high_adj", "low_adj"):
        inputs[field] = pd.Series(dtype=float)
    expected_natr = []
    expected_rv = []
    for sid, level, sigma in (("stock:A", 10, 0.01), ("etf:B", 100, 0.03)):
        close = level * np.exp(np.cumsum(rng.normal(0, sigma, 160)))
        high, low = close * 1.02, close * 0.99
        index = pd.MultiIndex.from_product([[sid], dates], names=["security_sid", "session_date"])
        for key, values in (("close_adj", close), ("high_adj", high), ("low_adj", low)):
            part = pd.Series(values, index=index)
            inputs[key] = part if inputs[key].empty else pd.concat([inputs[key], part])
        tr = [high[0] - low[0]] + [
            max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
            for i in range(1, len(close))
        ]
        natr = np.full(160, np.nan)
        rv = np.full(160, np.nan)
        for i in range(19, 160):
            natr[i] = sum(tr[i - 19 : i + 1]) / 20 / close[i]
        for i in range(126, 160):
            returns = np.log(close[i - 125 : i + 1] / close[i - 126 : i])
            mean = sum(returns) / 126
            rv[i] = (sum((x - mean) ** 2 for x in returns) / 125) ** 0.5 * 252**0.5
        expected_natr.append(pd.Series(natr, index=index))
        expected_rv.append(pd.Series(rv, index=index))
    result = ExpressionRuntime(inputs).evaluate_definitions(definitions)
    np.testing.assert_allclose(
        result.outputs["core.normalized_atr.w20"],
        pd.concat(expected_natr).sort_index(),
        equal_nan=True,
        atol=1e-12,
    )
    np.testing.assert_allclose(
        result.outputs["core.realized_volatility.w126"],
        pd.concat(expected_rv).sort_index(),
        equal_nan=True,
        atol=1e-12,
    )


def test_state_ties_first_ready_hysteresis_missing_and_checkpoint_replay() -> None:
    machine = ExpandingPercentileStateMachine(binding(), rule())
    values = [1, 2, 3, 4, 5, 100, 101, None, 4, 3]
    events = [machine.observe(observation(i, value)) for i, value in enumerate(values)]
    assert events[5].percentile == 1
    assert events[5].state_after == "neutral"  # Frozen research initialization.
    assert events[6].state_after == "defensive"
    assert events[7].state_after == "defensive" and not events[7].valid_state_observation
    assert events[8].percentile == 4 / 7  # Includes ties, excludes current sample.
    assert events[8].state_after == "neutral"
    checkpoint = TimingCheckpoint.model_validate_json(machine.checkpoint().model_dump_json())
    resumed = ExpandingPercentileStateMachine(binding(), rule(), checkpoint=checkpoint)
    assert resumed.observe(observation(9, 3)) == events[-1]
    assert resumed.checkpoint() == checkpoint
    assert resumed.observe(observation(10, 200)) == machine.observe(observation(10, 200))
    with pytest.raises(ValueError, match="conflicting replay"):
        resumed.observe(observation(10, 201))
    with pytest.raises(ValueError, match="another input"):
        ExpandingPercentileStateMachine(binding(), rule(risk_map=-1), checkpoint=checkpoint)


def test_prefix_invariance_and_explicit_first_ready_policy() -> None:
    def evaluate(values: list[float]) -> list[object]:
        machine = ExpandingPercentileStateMachine(
            binding(), rule(first_ready_policy="apply_thresholds")
        )
        return [machine.observe(observation(i, v)) for i, v in enumerate(values)]

    prefix = [1.0, 2.0, 3.0, 4.0, 5.0, 100.0]
    assert evaluate(prefix) == evaluate(prefix + [-1000.0, 1000.0])[: len(prefix)]
    event = evaluate(prefix)[-1]
    assert event.state_after == "defensive"


def test_future_inputs_and_invalid_thresholds_fail_closed() -> None:
    raw = observation(0, 1).model_dump()
    raw["known_at"] += timedelta(seconds=1)
    with pytest.raises(ValueError, match="not known"):
        TimingObservation.model_validate(raw)
    with pytest.raises(ValueError, match="thresholds"):
        rule(exit_percentile="0.900000000000000000")
    with pytest.raises(ValueError, match="NaN"):
        observation(0, float("nan"))


def test_overlay_preserves_parent_cash_and_restores_exact_parent_target() -> None:
    overlay = ScalarRiskOverlayRuleSeed(
        neutral_exposure="1.000000000000000000",
        defensive_floor="0.500000000000000000",
        cash_mode="CASH_ZERO",
    )
    parent = {"A": Decimal(".6"), "B": Decimal(".2")}
    defensive = compose_scalar_target(parent, "defensive", overlay)
    assert dict(defensive.asset_weights) == {"A": Decimal(".3"), "B": Decimal(".1")}
    assert defensive.cash_weight == Decimal(".6")
    restored = compose_scalar_target(parent, "neutral", overlay)
    assert dict(restored.asset_weights) == parent
    assert restored.cash_weight == Decimal(".2")
    with pytest.raises(ValueError, match="borrow"):
        compose_scalar_target({"A": Decimal("1.1")}, "neutral", overlay)


def test_candidate_factor_authority_cannot_disagree_with_version() -> None:
    document = json.loads((ROOT / "v0.25/registries/factors.v0.25.0.json").read_text("utf-8"))
    document["contract_version"] = "0.26.0"
    with pytest.raises(ValueError, match="authority"):
        FactorRegistry.model_validate(document)


def test_daily_timing_composes_one_next_session_target_and_keeps_latest_parent() -> None:
    machine = ExpandingPercentileStateMachine(binding(), rule())
    values = [1, 2, 3, 4, 5, 100, 101, None, 4, 3]
    events = [machine.observe(observation(i, value)) for i, value in enumerate(values)]
    dates = [observation(i, None).session_date for i in range(11)]
    overlay = ScalarRiskOverlayRuleSeed(
        neutral_exposure="1.000000000000000000",
        defensive_floor="0.000000000000000000",
        cash_mode="CASH_ZERO",
    )
    parents = {dates[0]: {"A": Decimal(1)}, dates[6]: {"B": Decimal(1)}}
    targets = build_timing_target_decisions(parents, events, dates, overlay)
    assert [t.decision_session for t in targets] == [dates[0], dates[6], dates[8]]
    assert [t.execution_session for t in targets] == [dates[1], dates[7], dates[9]]
    assert targets[1].parent_changed and targets[1].timing_changed
    assert targets[1].target.cash_weight == 1
    assert dict(targets[2].target.asset_weights) == {"B": Decimal(1)}
    assert targets[2].parent_decision_session == dates[6]
    fixed = build_timing_target_decisions({dates[0]: parents[dates[0]]}, events, dates, overlay)
    assert dict(fixed[-1].target.asset_weights) == {"A": Decimal(1)}
    with pytest.raises(ValueError, match="missing calendar"):
        build_timing_target_decisions(parents, events[:3] + events[4:], dates, overlay)
    with pytest.raises(ValueError, match="next legal"):
        build_timing_target_decisions(parents, events, dates[:-1], overlay)
