"""Compose framework decisions before the single shared execution loop."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal
from math import isinf
from typing import Literal
from uuid import UUID

import pandas as pd

from style_rotation.catalog.factor_selection import (
    FactorCrossSectionalBranch,
    FactorExperimentSelection,
    FactorTimingBranch,
)
from style_rotation.catalog.research_contract_types import (
    ExpandingPercentileTimingRuleSeed,
    ScalarRiskOverlayRuleSeed,
)
from style_rotation.catalog.strategy_framework import (
    CrossSectionalBranch,
    FrameworkExperimentSelection,
    Frequency,
    TimingBranch,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.run_context import ResolvedRunInputs
from style_rotation.experiment.schedule import schedule_period_is_complete
from style_rotation.strategy.market_timing import (
    ExpandingPercentileStateMachine,
    PortfolioTimingBinding,
    TimingObservation,
    TimingTargetDecision,
    compose_scalar_target,
)
from style_rotation.strategy.runtime import select_ranked_targets
from style_rotation.strategy.target_plan import InvestmentTargetPlan


@dataclass(frozen=True)
class FrameworkTargetResult:
    cross_sectional_frequency: Frequency | None
    timing_frequency: Frequency | None
    plan: InvestmentTargetPlan
    trace: pd.DataFrame


def daily_decision_calendar(inputs: ResolvedRunInputs) -> pd.DataFrame:
    frame = inputs.frame("calendar")
    frame = frame.loc[frame.calendar_key.isin(inputs.context.calendar_keys)].copy()
    frame["session_date"] = pd.to_datetime(frame.session_date).dt.date
    if frame.duplicated(["calendar_key", "session_date"]).any():
        raise ValueError("framework_calendar_duplicated")
    frame["close_at_utc"] = pd.to_datetime(frame.close_at_utc, utc=True)
    grouped = frame.groupby("session_date", sort=True)
    rows = [
        (day, g.close_at_utc.max())
        for day, g in grouped
        if g.calendar_key.nunique() == len(inputs.context.calendar_keys)
    ]
    return pd.DataFrame(rows, columns=["decision_id", "cutoff_at"])


def _due(day: date, next_day: date, frequency: Frequency | None) -> bool:
    return frequency is not None and (
        frequency == "daily"
        or schedule_period_is_complete(day, next_session=next_day, schedule_key=frequency)
    )


def eligible_subjects_on_session(inputs: ResolvedRunInputs, day: date) -> set[str]:
    if getattr(inputs.context, "unified_investment", None) is not None:
        from style_rotation.experiment.unified_eligibility import eligible_investment_sessions

        return {
            str(sid)
            for sid, days in eligible_investment_sessions(
                inputs.context.unified_investment, sessions=(day,)
            ).items()
            if day in days
        }
    return {
        str(s.security_sid)
        for s in inputs.context.security_asset_states
        if s.population_available
        and (s.effective_from is None or s.effective_from <= day)
        and (s.effective_to is None or day < s.effective_to)
    }


def cross_sectional_eligible(
    inputs: ResolvedRunInputs, day: date, frame: pd.DataFrame | None
) -> set[str]:
    eligible = eligible_subjects_on_session(inputs, day)
    if frame is not None and "factor_history_ready" in frame:
        pending = set(frame.loc[~frame.factor_history_ready, "security_sid"])
        eligible -= pending
    return eligible


def _close_full_investment_budget(weights: dict[str, Decimal]) -> dict[str, Decimal]:
    """Close only conversion dust from fully allocated selection slot shares."""
    if not weights:
        return {}
    if any(not w.is_finite() or w < 0 for w in weights.values()):
        raise ValueError("framework_selection_budget_invalid")
    total = sum(weights.values(), Decimal(0))
    if abs(total - 1) > Decimal("1e-12"):
        raise ValueError("framework_selection_budget_invalid")
    result = {
        sid: weight.quantize(Decimal("1e-18"), rounding=ROUND_DOWN)
        for sid, weight in sorted(weights.items())
    }
    largest = max(result, key=lambda sid: result[sid])
    result[largest] += Decimal(1) - sum(result.values(), Decimal(0))
    return result


def _equal_weights(sids: list[str]) -> dict[str, Decimal]:
    if not sids:
        return {}
    weight = Decimal(1) / len(sids)
    result = {sid: weight for sid in sids}
    result[sids[-1]] = Decimal(1) - weight * (len(sids) - 1)
    return _close_full_investment_budget(result)


def cross_sectional_coverage_gaps(
    selection: FrameworkExperimentSelection | FactorExperimentSelection,
    inputs: ResolvedRunInputs,
    scores: dict[str, pd.DataFrame],
) -> tuple[date, ...]:
    cross = next(
        (
            b
            for b in selection.branches
            if isinstance(b, (CrossSectionalBranch, FactorCrossSectionalBranch))
        ),
        None,
    )
    if cross is None:
        return ()
    indexed = {day: frame for day, frame in scores["cross_sectional"].groupby("decision_id")}
    days = tuple(daily_decision_calendar(inputs).decision_id)
    gaps = []
    for day, next_day in zip(days[:-1], days[1:], strict=True):
        if day < inputs.context.window.requested_start or not any(
            _due(day, next_day, f) for f in cross.frequencies
        ):
            continue
        frame = indexed.get(day)
        eligible = cross_sectional_eligible(inputs, day, frame)
        available = set() if frame is None else set(frame.loc[frame.score.notna(), "security_sid"])
        if eligible and not eligible.intersection(available):
            gaps.append(day)
    return tuple(gaps)


def build_framework_targets(
    selection: FrameworkExperimentSelection | FactorExperimentSelection,
    inputs: ResolvedRunInputs,
    daily_scores: dict[str, pd.DataFrame],
    *,
    input_fingerprint: str,
    only_pair: tuple[str | None, str | None] | None = None,
    check_cancelled: Callable[[], None] | None = None,
    next_execution_session: date | None = None,
    maintenance_stop_before: date | None = None,
) -> tuple[FrameworkTargetResult, ...]:
    """Scores: decision_id, security_sid, score, known_at; timing has one row per day."""
    calendar = daily_decision_calendar(inputs)
    days = tuple(calendar.decision_id)
    if next_execution_session is not None:
        if next_execution_session <= days[-1]:
            raise ValueError("framework_next_execution_session_not_after_data")
        days = (*days, next_execution_session)
    cutoffs = dict(zip(calendar.decision_id, calendar.cutoff_at, strict=True))
    cross = next(
        (
            b
            for b in selection.branches
            if isinstance(b, (CrossSectionalBranch, FactorCrossSectionalBranch))
        ),
        None,
    )
    timing = next(
        (b for b in selection.branches if isinstance(b, (TimingBranch, FactorTimingBranch))), None
    )
    indexed = {}
    for key, frame in daily_scores.items():
        if not {"decision_id", "security_sid", "score", "known_at"} <= set(frame):
            raise ValueError("framework_score_columns_missing")
        if frame.duplicated(["decision_id", "security_sid"]).any():
            raise ValueError("framework_scores_duplicated")
        for row in frame.itertuples():
            if (
                row.decision_id not in cutoffs
                or pd.Timestamp(row.known_at).tzinfo is None
                or pd.Timestamp(row.known_at) > cutoffs[row.decision_id]
            ):
                raise ValueError("framework_score_not_known_at_cutoff")
        if any(isinf(float(v)) for v in frame.score):
            raise ValueError("framework_score_infinite")
        indexed[key] = {day: g for day, g in frame.groupby("decision_id")}
    if set(indexed) != {b.framework for b in selection.branches}:
        raise ValueError("framework_scores_missing_or_extra")
    canonical_selection = selection.model_dump(mode="json")
    canonical_selection["branches"].sort(key=lambda b: b["framework"])
    for branch in canonical_selection["branches"]:
        branch["frequencies"].sort()
    results = []
    for cross_frequency, timing_frequency in selection.frequency_pairs():
        if only_pair is not None and (cross_frequency, timing_frequency) != only_pair:
            continue
        machine = None
        if timing is not None:
            rule = timing.rule.model_dump(exclude={"method", "reference_frequency"})
            rule.update(
                rule_type="expanding_percentile_hysteresis",
                observation_frequency="daily",
                activation="next_session",
            )
            for name in ("entry_percentile", "exit_percentile"):
                rule[name] = format(rule[name], ".18f")
            machine = ExpandingPercentileStateMachine(
                PortfolioTimingBinding(
                    scope="PORTFOLIO",
                    input_fingerprint=sha256_hexdigest(
                        {"inputs": input_fingerprint, "frequency": timing_frequency}
                    ),
                ),
                ExpandingPercentileTimingRuleSeed.model_validate(rule),
            )
        allocation = ScalarRiskOverlayRuleSeed(
            neutral_exposure="1.000000000000000000",
            defensive_floor=format(
                timing.triggered_target_exposure_percent / 100 if timing else Decimal(1), ".18f"
            ),
            cash_mode="CASH_ZERO",
        )
        base: dict[str, Decimal] = {}
        parent_day = None
        state: Literal["neutral", "defensive"] = "neutral"
        decisions = []
        trace = []
        for day, next_day in zip(days[:-1], days[1:], strict=True):
            if maintenance_stop_before is not None and next_day >= maintenance_stop_before:
                break
            if check_cancelled is not None:
                check_cancelled()
            in_window = inputs.context.window.requested_start <= day and (
                next_day <= inputs.context.window.result_end_session
                or (
                    next_execution_session == next_day
                    and day <= inputs.context.window.result_end_session
                )
            )
            cross_due = _due(day, next_day, cross_frequency) and in_window
            timing_due = _due(day, next_day, timing_frequency)
            before = state
            event = None
            if machine is not None:
                frame = indexed["timing"].get(day)
                if frame is not None and len(frame) != 1:
                    raise ValueError("timing_requires_one_portfolio_score")
                value = (
                    None
                    if frame is None or pd.isna(frame.score.iloc[0])
                    else float(frame.score.iloc[0])
                )
                event = machine.observe(
                    TimingObservation(
                        session_date=day,
                        known_at=cutoffs[day].to_pydatetime(),
                        decision_cutoff=cutoffs[day].to_pydatetime(),
                        raw_value=value,
                    ),
                    update_state=timing_due,
                )
                state = event.state_after
            selection_evidence: dict[str, object] = {}
            base_changed = cross_due or (cross is None and timing_due and in_window)
            if base_changed:
                eligible = eligible_subjects_on_session(inputs, day)
                if cross is not None:
                    frame = indexed["cross_sectional"].get(day)
                    eligible = cross_sectional_eligible(inputs, day, frame)
                    if frame is None and eligible:
                        raise ValueError("cross_sectional_scores_missing")
                    available = (
                        frame.loc[frame.security_sid.isin(eligible)].copy()
                        if frame is not None
                        else pd.DataFrame(columns=["security_sid", "score"])
                    )
                    available = available.loc[available.score.notna()].copy()
                    missing = sorted(eligible - set(available.security_sid))
                    if eligible and available.empty:
                        raise ValueError(f"cross_sectional_no_rankable_scores:{day}")
                    effective_k = min(cross.top_k, len(available))
                    warnings = []
                    if missing:
                        warnings.append("partial_score_coverage")
                    if effective_k < cross.top_k:
                        warnings.append("rankable_count_below_requested_k")
                    selection_evidence = {
                        "selection_eligible_count": len(eligible),
                        "selection_rankable_count": len(available),
                        "selection_requested_k": cross.top_k,
                        "selection_effective_k": effective_k,
                        "missing_score_security_sids": missing,
                        "selection_warnings": warnings,
                    }
                    _, positions = (
                        select_ranked_targets(
                            rankable_sids=available.security_sid.to_numpy(dtype=str),
                            rankable_values=available.score.to_numpy(dtype=float),
                            previous=frozenset(UUID(sid) for sid in base),
                            target_k=effective_k,
                            buffer_rank=cross.holding_buffer_rank,
                            security_by_text={sid: UUID(sid) for sid in eligible},
                        )
                        if effective_k
                        else ((), ())
                    )
                    base = _close_full_investment_budget(
                        {
                            str(p.security_sid): Decimal(str(p.slot_share)) / Decimal(effective_k)
                            for p in positions
                        }
                    )
                else:
                    base = _equal_weights(sorted(eligible))
                if cross is not None:
                    selection_evidence["selected_positions"] = {
                        str(p.security_sid): {
                            "rank": p.rank,
                            "retained_by_buffer": p.retained_by_buffer,
                        }
                        for p in positions
                    }
                parent_day = day
            changed = before != state
            if in_window and parent_day is not None and (base_changed or changed):
                target = compose_scalar_target(base, state, allocation)
                decisions.append(
                    TimingTargetDecision(day, next_day, parent_day, base_changed, changed, target)
                )
            trace.append(
                {
                    **selection_evidence,
                    "session_date": day,
                    "cross_sectional_due": cross_due,
                    "timing_due": timing_due,
                    "reference_count": None if event is None else event.reference_observations,
                    "risk_percentile": None if event is None else event.risk_percentile,
                    "state": state,
                    "base_decision_session": parent_day,
                    "base_asset_weights": {sid: str(weight) for sid, weight in base.items()},
                }
            )
        fingerprint = sha256_hexdigest(
            {
                "selection": canonical_selection,
                "frequencies": (cross_frequency, timing_frequency),
                "inputs": input_fingerprint,
                **(
                    {"next_execution_session": next_execution_session}
                    if next_execution_session
                    else {}
                ),
            }
        )
        results.append(
            FrameworkTargetResult(
                cross_frequency,
                timing_frequency,
                InvestmentTargetPlan(inputs.context.run_context_id, fingerprint, tuple(decisions)),
                pd.DataFrame(trace),
            )
        )
    return tuple(results)
