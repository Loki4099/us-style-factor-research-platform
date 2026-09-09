from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

import pytest

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolAssetState,
    AssetPoolMembershipInterval,
    ResolvedAssetPool,
)
from style_rotation.experiment.asset_eligibility import (
    AssetEligibilityError,
    build_dynamic_pool_eligibility,
    build_strict_subset_eligibility,
)


def _sid(key: str) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"eligibility:{key}")


def _state(
    key: str,
    *,
    effective_from: date,
    effective_to: date | None = None,
    market_key: str = "US",
    instrument_family: str = "stock",
    venue_mic: str = "XNYS",
    currency: str = "USD",
    calendar_key: str = "XNYS",
    is_tradable: bool = True,
) -> AssetPoolAssetState:
    security_sid = _sid(key)
    return AssetPoolAssetState(
        security_sid=security_sid,
        listing_sid=_sid(f"listing:{key}"),
        security_key=key,
        name=key,
        market_key=market_key,
        instrument_family=instrument_family,
        venue_mic=venue_mic,
        currency=currency,
        calendar_key=calendar_key,
        effective_from=effective_from,
        effective_to=effective_to,
        observed_at=None,
        data_admitted=True,
        reason_codes=(),
        is_tradable=is_tradable,
    )


def _pool(
    states: tuple[AssetPoolAssetState, ...],
    memberships: tuple[AssetPoolMembershipInterval, ...] = (),
) -> ResolvedAssetPool:
    return ResolvedAssetPool(
        asset_pool_revision_id=_sid("pool"),
        profile="research_backtest",
        activation_channel="research_eligibility_test",
        head_generation=1,
        universe_definition_id=_sid("universe"),
        universe_key="eligibility_test",
        membership_mode="reconstructed",
        membership_revision_id=_sid("membership"),
        data_binding_set_id=_sid("binding-set"),
        quality_gate_id=_sid("quality-gate"),
        knowledge_cutoff_at=datetime(2026, 9, 7, tzinfo=UTC),
        coverage_start=date(2020, 1, 1),
        coverage_end=date(2020, 1, 6),
        release_fingerprint=sha256_hexdigest({"pool": "eligibility-test"}),
        bindings=(),
        asset_states=states,
        membership_intervals=memberships,
    )


def test_dynamic_pool_uses_time_local_population_and_keeps_the_quality_gate() -> None:
    sessions = tuple(date(2020, 1, day) for day in range(1, 7))
    states = (
        _state("A", effective_from=sessions[0]),
        _state("B", effective_from=sessions[0]),
        _state("C", effective_from=sessions[0], effective_to=sessions[4]),
    )
    memberships = tuple(
        AssetPoolMembershipInterval(
            security_sid=_sid(key),
            effective_from=sessions[0],
            effective_to=None,
        )
        for key in ("A", "B", "C", "MISSING")
    )

    timeline = build_dynamic_pool_eligibility(
        _pool(states, memberships),
        sessions=sessions,
        security_sids=tuple(item.security_sid for item in states),
        factor_history_sessions=1,
        model_readiness_sessions=1,
        minimum_strategy_population=2,
        minimum_member_coverage_ratio=0.75,
        minimum_factor_coverage_ratio=0.9,
    )

    assert timeline.algorithm_key == "dynamic_time_local_pool_v1"
    assert timeline.active_counts == (3, 3, 3, 3, 2, 2)
    assert timeline.expected_member_counts == (4, 4, 4, 4, 4, 4)
    assert timeline.start_qualified == (False, False, True, True, False, False)
    assert timeline.decision_qualified == (False, True, True, True, False, False)
    assert timeline.required_start_population(2) == 3


def test_strict_subset_requires_every_asset_before_start_and_never_replaces_one() -> None:
    sessions = tuple(date(2020, 1, day) for day in range(1, 7))
    states = (
        _state("A", effective_from=sessions[0]),
        _state("B", effective_from=sessions[1], effective_to=sessions[5]),
    )

    timeline = build_strict_subset_eligibility(
        _pool(states),
        sessions=sessions,
        security_sids=tuple(item.security_sid for item in states),
        factor_history_sessions=1,
        model_readiness_sessions=1,
        minimum_strategy_population=1,
        minimum_factor_coverage_ratio=0.9,
    )

    assert timeline.algorithm_key == "strict_fixed_subset_v1"
    assert timeline.start_qualified == (False, False, False, True, True, False)
    assert timeline.active_counts[-1] == 1
    assert timeline.decision_qualified[-1] is True
    assert timeline.selected_security_count == 2
    assert timeline.required_start_population(3) == 2


def test_dynamic_member_floor_starts_at_evaluation_without_resetting_model_history() -> None:
    sessions = tuple(date(2020, 1, day) for day in range(1, 5))
    states = tuple(_state(key, effective_from=sessions[0]) for key in ("A", "B", "C"))
    memberships = tuple(
        AssetPoolMembershipInterval(
            security_sid=_sid(key),
            effective_from=sessions[0],
            effective_to=sessions[2] if key == "MISSING" else None,
        )
        for key in ("A", "B", "C", "MISSING")
    )

    timeline = build_dynamic_pool_eligibility(
        _pool(states, memberships),
        sessions=sessions,
        security_sids=tuple(item.security_sid for item in states),
        factor_history_sessions=0,
        model_readiness_sessions=1,
        minimum_strategy_population=2,
        minimum_member_coverage_ratio=1.0,
        minimum_factor_coverage_ratio=0.9,
    )

    assert timeline.expected_member_counts == (4, 4, 3, 3)
    assert timeline.start_qualified == (False, False, True, True)


def test_dynamic_pool_does_not_stop_when_a_new_asset_is_still_warming_up() -> None:
    sessions = tuple(date(2020, 1, day) for day in range(1, 7))
    states = (
        _state("A", effective_from=sessions[0]),
        _state("B", effective_from=sessions[0]),
        _state("NEW", effective_from=sessions[3]),
    )

    timeline = build_dynamic_pool_eligibility(
        _pool(states),
        sessions=sessions,
        security_sids=tuple(item.security_sid for item in states),
        factor_history_sessions=1,
        model_readiness_sessions=1,
        minimum_strategy_population=2,
        minimum_member_coverage_ratio=0.0,
        minimum_factor_coverage_ratio=0.9,
    )

    assert timeline.active_counts == (2, 2, 2, 3, 3, 3)
    assert timeline.factor_ready_counts == (0, 2, 2, 2, 3, 3)
    assert timeline.start_qualified == (False, False, True, True, True, True)
    assert timeline.decision_qualified == (False, True, True, True, True, True)


def test_strict_subset_rejects_a_whitelist_smaller_than_the_strategy() -> None:
    sessions = (date(2020, 1, 1), date(2020, 1, 2))
    state = _state("A", effective_from=sessions[0])

    with pytest.raises(
        AssetEligibilityError,
        match="asset_subset_is_smaller_than_strategy_population",
    ):
        build_strict_subset_eligibility(
            _pool((state,)),
            sessions=sessions,
            security_sids=(state.security_sid,),
            factor_history_sessions=0,
            model_readiness_sessions=0,
            minimum_strategy_population=2,
            minimum_factor_coverage_ratio=0.9,
        )


def test_missing_market_session_resets_contiguous_factor_history() -> None:
    sessions = tuple(date(2020, 1, day) for day in range(1, 7))
    states = (
        _state("A", effective_from=sessions[0], effective_to=sessions[2]),
        _state("A", effective_from=sessions[3]),
    )

    timeline = build_strict_subset_eligibility(
        _pool(states),
        sessions=sessions,
        security_sids=(_sid("A"),),
        factor_history_sessions=1,
        model_readiness_sessions=0,
        minimum_strategy_population=1,
        minimum_factor_coverage_ratio=1.0,
    )

    assert timeline.active_counts == (1, 1, 0, 1, 1, 1)
    assert timeline.factor_ready_counts == (0, 1, 0, 0, 1, 1)
    assert timeline.start_qualified == (False, True, False, False, True, True)


def test_compiler_population_excludes_suspended_security_without_erasing_history() -> None:
    sessions = tuple(date(2020, 1, day) for day in range(1, 7))
    states = (
        _state("A", effective_from=sessions[0], effective_to=sessions[2]),
        _state(
            "A",
            effective_from=sessions[2],
            effective_to=sessions[3],
            is_tradable=False,
        ),
        _state("A", effective_from=sessions[3]),
    )

    timeline = build_strict_subset_eligibility(
        _pool(states),
        sessions=sessions,
        security_sids=(_sid("A"),),
        factor_history_sessions=1,
        model_readiness_sessions=0,
        minimum_strategy_population=1,
        minimum_factor_coverage_ratio=1.0,
    )

    assert timeline.active_counts == (1, 1, 0, 1, 1, 1)
    assert timeline.factor_ready_counts == (0, 1, 0, 1, 1, 1)
    assert timeline.decision_qualified == (False, True, False, True, True, True)


def test_asset_runtime_scope_supports_a_cn_etf_pool_without_descriptive_taxonomy() -> None:
    states = (
        _state(
            "CN:510050",
            effective_from=date(2005, 2, 23),
            market_key="CN",
            instrument_family="etf",
            venue_mic="XSHG",
            currency="CNY",
            calendar_key="XSHG",
        ),
        _state(
            "CN:159915",
            effective_from=date(2011, 12, 9),
            market_key="CN",
            instrument_family="etf",
            venue_mic="XSHE",
            currency="CNY",
            calendar_key="XSHE",
        ),
    )

    scope = _pool(states).runtime_scope()

    assert scope.universe_key == "eligibility_test"
    assert scope.market_keys == ("CN",)
    assert scope.instrument_families == ("etf",)
    assert scope.currencies == ("CNY",)
    assert scope.calendar_keys == ("XSHE", "XSHG")
