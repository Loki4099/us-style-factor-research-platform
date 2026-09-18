"""Frequency is introduced exactly once at the v0.24 Decision Schedule boundary."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Literal

import pandas as pd

from style_rotation.catalog.research_methods import (
    DecisionScheduleSeed,
    current_research_method_registry,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.calendar import XNYSCalendarGenerator, XSHGCalendarGenerator
from style_rotation.experiment.run_context import ResolvedRunContext, ResolvedRunInputs

ScheduleKey = Literal["daily", "weekly", "monthly"]


class DecisionScheduleError(ValueError):
    """A schedule cannot be derived from the exact run calendar."""


@dataclass(frozen=True, slots=True)
class DecisionPoint:
    decision_session: date
    cutoff_at: datetime
    execution_session: date

    def __post_init__(self) -> None:
        if self.cutoff_at.tzinfo is None or self.cutoff_at.utcoffset() is None:
            raise DecisionScheduleError("decision_schedule_cutoff_is_naive")
        if self.execution_session <= self.decision_session:
            raise DecisionScheduleError("decision_schedule_execution_does_not_follow_decision")


@dataclass(frozen=True, slots=True)
class DecisionSchedule:
    schedule_id: uuid.UUID
    schedule_fingerprint: str
    schedule_key: ScheduleKey
    frequency: ScheduleKey
    calendar_revision_id: uuid.UUID
    execution_rule: str
    decisions: tuple[DecisionPoint, ...]
    reused: bool = False

    def __post_init__(self) -> None:
        if self.schedule_key != self.frequency:
            raise DecisionScheduleError("decision_schedule_key_frequency_mismatch")
        if len(self.schedule_fingerprint) != 64:
            raise DecisionScheduleError("decision_schedule_fingerprint_is_not_sha256")
        decision_dates = tuple(item.decision_session for item in self.decisions)
        execution_dates = tuple(item.execution_session for item in self.decisions)
        if not decision_dates or decision_dates != tuple(sorted(set(decision_dates))):
            raise DecisionScheduleError("decision_schedule_sessions_are_not_unique_sorted")
        if execution_dates != tuple(sorted(set(execution_dates))):
            raise DecisionScheduleError(
                "decision_schedule_execution_sessions_are_not_unique_sorted"
            )

    def to_frame(self) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "schedule_id": str(self.schedule_id),
                "frequency": self.frequency,
                "decision_session": [item.decision_session for item in self.decisions],
                "cutoff_at": [item.cutoff_at for item in self.decisions],
                "execution_session": [item.execution_session for item in self.decisions],
                "execution_rule": self.execution_rule,
                "calendar_revision_id": str(self.calendar_revision_id),
            }
        )


class DecisionScheduleService:
    """Build and exactly reuse small immutable schedules from one frozen calendar."""

    def __init__(self) -> None:
        self._cache: dict[str, DecisionSchedule] = {}
        self._calendar_axes: dict[str, tuple[tuple[date, ...], dict[date, datetime]]] = {}
        self._schedule_run_contexts: dict[str, str] = {}
        self._calendar_run_contexts: dict[str, str] = {}

    def build(
        self,
        inputs: ResolvedRunInputs,
        *,
        schedule_key: ScheduleKey,
    ) -> DecisionSchedule:
        context = inputs.context
        policy = _schedule_policy(schedule_key)
        calendar_key = sha256_hexdigest(
            {
                "run_context_id": context.run_context_id,
                "calendar_revision_id": context.calendar_revision_id,
                "calendar_keys": context.calendar_keys,
            }
        )
        calendar_axis = self._calendar_axes.get(calendar_key)
        if calendar_axis is None:
            calendar_axis = _common_sessions(inputs._frame_view("calendar"), context=context)
            self._calendar_axes[calendar_key] = calendar_axis
            self._calendar_run_contexts[calendar_key] = context.run_context_id
        sessions, close_by_session = calendar_axis
        candidates = _sample_decisions(sessions, schedule_key=schedule_key)
        session_index = {session: ordinal for ordinal, session in enumerate(sessions)}
        decisions: list[DecisionPoint] = []
        for session in candidates:
            if not (
                context.window.first_decision_session
                <= session
                <= context.window.last_valid_decision_session
            ):
                continue
            ordinal = session_index[session]
            if ordinal + 1 >= len(sessions):
                continue
            execution = sessions[ordinal + 1]
            if not (
                context.window.first_execution_session
                <= execution
                <= context.window.last_valid_execution_session
            ):
                continue
            decisions.append(DecisionPoint(session, close_by_session[session], execution))
        frozen = tuple(decisions)
        if not frozen:
            raise DecisionScheduleError("decision_schedule_has_no_executable_decisions")
        identity = {
            "calendar_revision_id": context.calendar_revision_id,
            "frequency": schedule_key,
            "decision_session_range": (
                frozen[0].decision_session,
                frozen[-1].decision_session,
            ),
            "execution_rule": policy.execution_rule,
        }
        fingerprint = sha256_hexdigest(identity)
        cached = self._cache.get(fingerprint)
        if cached is not None:
            return replace(cached, reused=True)
        result = DecisionSchedule(
            schedule_id=uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"migratorybird:v0.24:decision-schedule:{fingerprint}",
            ),
            schedule_fingerprint=fingerprint,
            schedule_key=schedule_key,
            frequency=schedule_key,
            calendar_revision_id=context.calendar_revision_id,
            execution_rule=policy.execution_rule,
            decisions=frozen,
        )
        self._cache[fingerprint] = result
        self._schedule_run_contexts[fingerprint] = context.run_context_id
        return result

    def build_product_target(
        self,
        inputs: ResolvedRunInputs,
        *,
        schedule_key: ScheduleKey,
    ) -> DecisionSchedule:
        """Append a due close-to-next-session target without inventing a future Bar.

        Backtests may only schedule a decision when both its decision and
        execution sessions have completed market data.  A Product is different:
        after the latest completed period close it must publish a target for the
        next known exchange session, whose price is necessarily still unknown.
        """

        base = self.build(inputs, schedule_key=schedule_key)
        context = inputs.context
        calendar_key = sha256_hexdigest(
            {
                "run_context_id": context.run_context_id,
                "calendar_revision_id": context.calendar_revision_id,
                "calendar_keys": context.calendar_keys,
            }
        )
        sessions, close_by_session = self._calendar_axes[calendar_key]
        completed_session = sessions[-1]
        execution_session = next_market_session(
            market_key=_one_market_key(context.market_keys),
            after=completed_session,
        )
        if not schedule_period_is_complete(
            completed_session,
            next_session=execution_session,
            schedule_key=schedule_key,
        ):
            return base
        if completed_session <= base.decisions[-1].decision_session:
            return base
        frozen = (
            *base.decisions,
            DecisionPoint(
                decision_session=completed_session,
                cutoff_at=close_by_session[completed_session],
                execution_session=execution_session,
            ),
        )
        identity = {
            "calendar_revision_id": context.calendar_revision_id,
            "frequency": schedule_key,
            "decision_session_range": (
                frozen[0].decision_session,
                frozen[-1].decision_session,
            ),
            "execution_rule": base.execution_rule,
            "product_target_projection": {
                "completed_decision_session": completed_session,
                "next_exchange_session": execution_session,
            },
        }
        fingerprint = sha256_hexdigest(identity)
        cached = self._cache.get(fingerprint)
        if cached is not None:
            return replace(cached, reused=True)
        result = DecisionSchedule(
            schedule_id=uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"migratorybird:v0.24:decision-schedule:{fingerprint}",
            ),
            schedule_fingerprint=fingerprint,
            schedule_key=schedule_key,
            frequency=schedule_key,
            calendar_revision_id=context.calendar_revision_id,
            execution_rule=base.execution_rule,
            decisions=frozen,
        )
        self._cache[fingerprint] = result
        self._schedule_run_contexts[fingerprint] = context.run_context_id
        return result

    def evict_run_context(self, run_context_id: str) -> bool:
        """Release schedules and parsed calendar axes owned by one experiment."""

        schedule_keys = tuple(
            key for key, owner in self._schedule_run_contexts.items() if owner == run_context_id
        )
        calendar_keys = tuple(
            key for key, owner in self._calendar_run_contexts.items() if owner == run_context_id
        )
        for key in schedule_keys:
            self._cache.pop(key, None)
            self._schedule_run_contexts.pop(key, None)
        for key in calendar_keys:
            self._calendar_axes.pop(key, None)
            self._calendar_run_contexts.pop(key, None)
        return bool(schedule_keys or calendar_keys)


def _schedule_policy(schedule_key: ScheduleKey) -> DecisionScheduleSeed:
    matches = tuple(
        item
        for item in current_research_method_registry().decision_schedules
        if item.schedule_key == schedule_key
    )
    if len(matches) != 1:
        raise DecisionScheduleError(f"decision_schedule_policy_is_not_unique:{schedule_key}")
    return matches[0]


def _common_sessions(
    calendar: pd.DataFrame,
    *,
    context: ResolvedRunContext,
) -> tuple[tuple[date, ...], dict[date, datetime]]:
    required = {"calendar_key", "session_date", "open_at_utc", "close_at_utc"}
    if not required.issubset(calendar.columns):
        raise DecisionScheduleError("decision_schedule_calendar_schema_is_incomplete")
    frame = calendar.loc[
        calendar["calendar_key"].astype(str).isin(context.calendar_keys),
        sorted(required),
    ].copy()
    if frame.empty or frame.duplicated(["calendar_key", "session_date"]).any():
        raise DecisionScheduleError("decision_schedule_calendar_is_empty_or_duplicated")
    frame["session_date"] = pd.to_datetime(frame["session_date"], errors="raise").dt.date
    frame["open_at_utc"] = pd.to_datetime(frame["open_at_utc"], errors="raise", utc=True)
    frame["close_at_utc"] = pd.to_datetime(frame["close_at_utc"], errors="raise", utc=True)
    if bool((frame["open_at_utc"] >= frame["close_at_utc"]).any()):
        raise DecisionScheduleError("decision_schedule_calendar_session_is_invalid")
    grouped = frame.groupby("session_date", sort=True)
    common = tuple(
        session
        for session, rows in grouped
        if set(rows["calendar_key"].astype(str)) == set(context.calendar_keys)
    )
    if not common:
        raise DecisionScheduleError("decision_schedule_has_no_common_sessions")
    close_by_session = {
        session: grouped.get_group(session)["close_at_utc"].max().to_pydatetime()
        for session in common
    }
    return common, close_by_session


def _sample_decisions(
    sessions: tuple[date, ...],
    *,
    schedule_key: ScheduleKey,
) -> tuple[date, ...]:
    if schedule_key == "daily":
        return sessions
    grouped: dict[tuple[int, int], date] = {}
    for session in sessions:
        if schedule_key == "weekly":
            iso = session.isocalendar()
            group = (iso.year, iso.week)
        else:
            group = (session.year, session.month)
        grouped[group] = session
    return tuple(grouped[key] for key in sorted(grouped))


def next_market_session(*, market_key: str, after: date) -> date:
    generator = XSHGCalendarGenerator() if market_key == "CN" else XNYSCalendarGenerator()
    generated = generator.generate(after + timedelta(days=1), after + timedelta(days=14))
    return generated.sessions[0].session_date


def schedule_period_is_complete(
    session: date,
    *,
    next_session: date,
    schedule_key: ScheduleKey,
) -> bool:
    if next_session <= session:
        raise DecisionScheduleError("decision_schedule_next_session_is_not_later")
    if schedule_key == "daily":
        return True
    if schedule_key == "weekly":
        current = session.isocalendar()
        following = next_session.isocalendar()
        return (current.year, current.week) != (following.year, following.week)
    return (session.year, session.month) != (next_session.year, next_session.month)


def _one_market_key(values: tuple[str, ...]) -> str:
    if len(values) != 1 or values[0] not in {"US", "CN"}:
        raise DecisionScheduleError("product_target_market_is_not_supported")
    return values[0]


__all__ = [
    "DecisionPoint",
    "DecisionSchedule",
    "DecisionScheduleError",
    "DecisionScheduleService",
    "ScheduleKey",
    "next_market_session",
    "schedule_period_is_complete",
]
