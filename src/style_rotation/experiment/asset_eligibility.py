"""Configuration-specific Asset eligibility for v0.24 experiments.

The Asset layer publishes objective, time-local facts.  This module applies
the two experiment-owned interpretations of those facts: a dynamic pool and
an explicit fixed Security whitelist.  It does not read SQL or mutate either
the Asset Pool or the browser draft.
"""

from __future__ import annotations

import uuid
from bisect import bisect_left
from dataclasses import dataclass
from datetime import date
from math import ceil
from typing import Literal

from style_rotation.data.asset_pool import ResolvedAssetPool

AssetEligibilityAlgorithmKey = Literal[
    "dynamic_time_local_pool_v1",
    "strict_fixed_subset_v1",
]


class AssetEligibilityError(ValueError):
    """An experiment Asset selection cannot produce a valid eligibility timeline."""


@dataclass(frozen=True, slots=True)
class AssetEligibilityTimeline:
    algorithm_key: AssetEligibilityAlgorithmKey
    selected_security_count: int
    minimum_strategy_population: int
    minimum_member_coverage_ratio: float
    minimum_factor_coverage_ratio: float
    active_counts: tuple[int, ...]
    factor_ready_counts: tuple[int, ...]
    expected_member_counts: tuple[int, ...]
    start_qualified: tuple[bool, ...]
    decision_qualified: tuple[bool, ...]

    def __post_init__(self) -> None:
        lengths = {
            len(self.active_counts),
            len(self.factor_ready_counts),
            len(self.expected_member_counts),
            len(self.start_qualified),
            len(self.decision_qualified),
        }
        if lengths == {0} or len(lengths) != 1:
            raise AssetEligibilityError("asset_eligibility_timeline_lengths_differ")
        if self.selected_security_count < 1 or self.minimum_strategy_population < 1:
            raise AssetEligibilityError("asset_eligibility_population_is_invalid")
        if not 0 <= self.minimum_member_coverage_ratio <= 1:
            raise AssetEligibilityError("asset_eligibility_member_coverage_is_invalid")
        if not 0 < self.minimum_factor_coverage_ratio <= 1:
            raise AssetEligibilityError("asset_eligibility_factor_coverage_is_invalid")

    def required_start_population(self, index: int) -> int:
        if self.algorithm_key == "strict_fixed_subset_v1":
            return self.selected_security_count
        return max(
            self.minimum_strategy_population,
            ceil(
                self.expected_member_counts[index]
                * self.minimum_member_coverage_ratio
            ),
        )


def build_dynamic_pool_eligibility(
    pool: ResolvedAssetPool,
    *,
    sessions: tuple[date, ...],
    security_sids: tuple[uuid.UUID, ...],
    factor_history_sessions: int,
    model_readiness_sessions: int,
    minimum_strategy_population: int,
    minimum_member_coverage_ratio: float,
    minimum_factor_coverage_ratio: float,
) -> AssetEligibilityTimeline:
    """Qualify a time-local pool without freezing all historical identities."""

    active, factor_ready, expected = _readiness_counts(
        pool,
        sessions=sessions,
        security_sids=security_sids,
        factor_history_sessions=factor_history_sessions,
    )
    # A dynamic pool admits a Security only after that Security has satisfied
    # this experiment's Factor history.  A newly listed member is therefore
    # pending, not a reason to invalidate the already-ready cross-section.
    # Objective PIT/member coverage remains measured against all active facts
    # below, independently from configuration-specific readiness.
    model_training_ready = tuple(
        factor_ready[index] >= minimum_strategy_population
        for index in range(len(sessions))
    )
    model_ready = _consecutive_readiness(
        model_training_ready,
        required_sessions=model_readiness_sessions,
    )
    start = tuple(
        model_ready[index]
        and _member_coverage(active[index], expected[index])
        >= minimum_member_coverage_ratio
        for index in range(len(sessions))
    )
    decisions = tuple(
        _dynamic_population_is_qualified(
            active_count=active[index],
            factor_ready_count=factor_ready[index],
            expected_member_count=expected[index],
            minimum_population=minimum_strategy_population,
            minimum_member_coverage_ratio=minimum_member_coverage_ratio,
            minimum_factor_coverage_ratio=minimum_factor_coverage_ratio,
        )
        for index in range(len(sessions))
    )
    return AssetEligibilityTimeline(
        algorithm_key="dynamic_time_local_pool_v1",
        selected_security_count=len(security_sids),
        minimum_strategy_population=minimum_strategy_population,
        minimum_member_coverage_ratio=minimum_member_coverage_ratio,
        minimum_factor_coverage_ratio=minimum_factor_coverage_ratio,
        active_counts=active,
        factor_ready_counts=factor_ready,
        expected_member_counts=expected,
        start_qualified=start,
        decision_qualified=decisions,
    )


def build_strict_subset_eligibility(
    pool: ResolvedAssetPool,
    *,
    sessions: tuple[date, ...],
    security_sids: tuple[uuid.UUID, ...],
    factor_history_sessions: int,
    model_readiness_sessions: int,
    minimum_strategy_population: int,
    minimum_factor_coverage_ratio: float,
) -> AssetEligibilityTimeline:
    """Require every whitelisted Security through the complete pre-start history.

    After the start, the whitelist remains immutable but objective membership
    may change.  A departed or not-yet-member Security is never silently
    replaced by an unselected Security; subsequent decisions only continue
    while the remaining time-local subset can still satisfy the Strategy.
    """

    active, factor_ready, expected = _readiness_counts(
        pool,
        sessions=sessions,
        security_sids=security_sids,
        factor_history_sessions=factor_history_sessions,
    )
    selected_count = len(security_sids)
    if minimum_strategy_population > selected_count:
        raise AssetEligibilityError("asset_subset_is_smaller_than_strategy_population")
    every_selected_factor_ready = tuple(
        active[index] == selected_count and factor_ready[index] == selected_count
        for index in range(len(sessions))
    )
    start = _consecutive_readiness(
        every_selected_factor_ready,
        required_sessions=model_readiness_sessions,
    )
    decisions = tuple(
        _decision_is_qualified(
            active_count=active[index],
            factor_ready_count=factor_ready[index],
            minimum_population=minimum_strategy_population,
            minimum_factor_coverage_ratio=minimum_factor_coverage_ratio,
        )
        for index in range(len(sessions))
    )
    return AssetEligibilityTimeline(
        algorithm_key="strict_fixed_subset_v1",
        selected_security_count=selected_count,
        minimum_strategy_population=minimum_strategy_population,
        minimum_member_coverage_ratio=1.0,
        minimum_factor_coverage_ratio=minimum_factor_coverage_ratio,
        active_counts=active,
        factor_ready_counts=factor_ready,
        expected_member_counts=expected,
        start_qualified=start,
        decision_qualified=decisions,
    )


def _readiness_counts(
    pool: ResolvedAssetPool,
    *,
    sessions: tuple[date, ...],
    security_sids: tuple[uuid.UUID, ...],
    factor_history_sessions: int,
) -> tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...]]:
    if not sessions or factor_history_sessions < 0:
        raise AssetEligibilityError("asset_eligibility_sessions_or_history_is_invalid")
    selected = set(security_sids)
    if not selected or len(selected) != len(security_sids):
        raise AssetEligibilityError("asset_eligibility_security_ids_are_invalid")
    factor_availability_by_security = {
        security_sid: [False] * len(sessions) for security_sid in security_sids
    }
    tradability_by_security = {
        security_sid: [False] * len(sessions) for security_sid in security_sids
    }
    expected_delta = [0] * (len(sessions) + 1)
    for state in pool.asset_states:
        if not state.population_available or state.security_sid not in selected:
            continue
        start = 0 if state.effective_from is None else bisect_left(sessions, state.effective_from)
        stop = (
            len(sessions)
            if state.effective_to is None
            else bisect_left(sessions, state.effective_to)
        )
        factor_availability_by_security[state.security_sid][start:stop] = [True] * (
            stop - start
        )
        if state.is_tradable:
            tradability_by_security[state.security_sid][start:stop] = [True] * (
                stop - start
            )
    membership_intervals = pool.membership_intervals
    if membership_intervals:
        for interval in membership_intervals:
            start = bisect_left(sessions, interval.effective_from)
            stop = (
                len(sessions)
                if interval.effective_to is None
                else bisect_left(sessions, interval.effective_to)
            )
            expected_delta[start] += 1
            expected_delta[stop] -= 1

    active = [0] * len(sessions)
    ready = [0] * len(sessions)
    for security_sid, availability in factor_availability_by_security.items():
        consecutive_history_count = 0
        tradability = tradability_by_security[security_sid]
        for index, factor_available in enumerate(availability):
            if not factor_available:
                # Factor expressions are evaluated on the complete session
                # grid.  A missing market observation breaks a rolling window,
                # so pre-gap observations cannot be counted as contiguous
                # warm-up after the Security returns.
                consecutive_history_count = 0
                continue
            consecutive_history_count += 1
            if not tradability[index]:
                # A suspension can retain a valid valuation Bar.  It excludes
                # the Security from today's executable cross-section without
                # discarding otherwise valid Factor history.
                continue
            active[index] += 1
            if consecutive_history_count > factor_history_sessions:
                ready[index] += 1
    expected: list[int] = []
    expected_count = 0
    for index in range(len(sessions)):
        expected_count += expected_delta[index]
        expected.append(expected_count if membership_intervals else active[index])
    if max(active, default=0) == 0:
        raise AssetEligibilityError("asset_eligibility_has_no_usable_sessions")
    return tuple(active), tuple(ready), tuple(expected)


def _consecutive_readiness(
    values: tuple[bool, ...],
    *,
    required_sessions: int,
) -> tuple[bool, ...]:
    if required_sessions < 0:
        raise AssetEligibilityError("asset_eligibility_model_history_is_negative")
    streak = 0
    result: list[bool] = []
    for value in values:
        streak = streak + 1 if value else 0
        result.append(streak >= required_sessions + 1)
    return tuple(result)


def _decision_is_qualified(
    *,
    active_count: int,
    factor_ready_count: int,
    minimum_population: int,
    minimum_factor_coverage_ratio: float,
) -> bool:
    return (
        active_count >= minimum_population
        and factor_ready_count >= minimum_population
        and _factor_coverage(factor_ready_count, active_count)
        >= minimum_factor_coverage_ratio
    )


def _dynamic_population_is_qualified(
    *,
    active_count: int,
    factor_ready_count: int,
    expected_member_count: int,
    minimum_population: int,
    minimum_member_coverage_ratio: float,
    minimum_factor_coverage_ratio: float,
) -> bool:
    del minimum_factor_coverage_ratio
    return (
        factor_ready_count >= minimum_population
        and _member_coverage(active_count, expected_member_count)
        >= minimum_member_coverage_ratio
    )


def _factor_coverage(factor_ready_count: int, active_count: int) -> float:
    return 0.0 if active_count <= 0 else factor_ready_count / active_count


def _member_coverage(active_count: int, expected_member_count: int) -> float:
    return 0.0 if expected_member_count <= 0 else active_count / expected_member_count


__all__ = [
    "AssetEligibilityAlgorithmKey",
    "AssetEligibilityError",
    "AssetEligibilityTimeline",
    "build_dynamic_pool_eligibility",
    "build_strict_subset_eligibility",
]
