from __future__ import annotations

import importlib.metadata
from functools import lru_cache
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import exchange_calendars as xcals
import pandas as pd


@dataclass(frozen=True, slots=True)
class TradingSession:
    session_date: date
    open_at_utc: datetime
    close_at_utc: datetime
    is_early_close: bool


@dataclass(frozen=True, slots=True)
class GeneratedCalendar:
    calendar_key: str
    library_name: str
    library_version: str
    coverage_start: date
    coverage_end: date
    sessions: tuple[TradingSession, ...]


class XNYSCalendarGenerator:
    @staticmethod
    @lru_cache(maxsize=64)
    def generate(start: date, end_inclusive: date) -> GeneratedCalendar:
        if start > end_inclusive:
            raise ValueError("Calendar start must not be after end")
        # exchange-calendars otherwise builds a moving default window around
        # ``today``.  A frozen historical research calendar must instead be
        # constructed for the exact requested interval; relying on the moving
        # default made valid pre-2006 sessions disappear as wall-clock time
        # advanced.
        # ``exchange_calendars`` requires the constructor's start to be
        # strictly earlier than its end, even though ``sessions_in_range``
        # accepts a one-session inclusive interval. Widen only the calendar
        # construction window; the returned labels stay clipped to the exact
        # caller-requested range below.
        construction_end = max(end_inclusive, start + timedelta(days=1))
        calendar = xcals.get_calendar("XNYS", start=str(start), end=str(construction_end))
        requested_start = pd.Timestamp(start)
        requested_end = pd.Timestamp(end_inclusive)
        # The constructor's first/last labels are trading sessions rather than
        # the requested civil-date boundaries. ``sessions_in_range`` therefore
        # rejects an otherwise valid interval that begins or ends on a holiday.
        # Filter the generated public session index directly so civil-date
        # coverage remains exact without extending the published result.
        labels = calendar.sessions[
            (calendar.sessions >= requested_start) & (calendar.sessions <= requested_end)
        ]
        sessions: list[TradingSession] = []
        regular_duration = timedelta(hours=6, minutes=30)
        for label in labels:
            open_at = calendar.session_open(label).to_pydatetime().astimezone(UTC)
            close_at = calendar.session_close(label).to_pydatetime().astimezone(UTC)
            sessions.append(
                TradingSession(
                    session_date=label.date(),
                    open_at_utc=open_at,
                    close_at_utc=close_at,
                    is_early_close=close_at - open_at < regular_duration,
                )
            )
        if not sessions:
            raise ValueError("Requested XNYS range contains no trading sessions")
        return GeneratedCalendar(
            calendar_key="XNYS",
            library_name="exchange_calendars",
            library_version=importlib.metadata.version("exchange-calendars"),
            coverage_start=start,
            coverage_end=end_inclusive,
            sessions=tuple(sessions),
        )
class XSHGCalendarGenerator:
    """Generate the shared mainland ETF session axis used by XSHG and XSHE.

    The v0.24 daily ETF scope uses one mainland session set.  The publication
    layer duplicates those sessions under both Listing calendar keys; this
    generator keeps the source calendar explicit instead of pretending CN is
    an XNYS schedule.
    """

    @staticmethod
    @lru_cache(maxsize=64)
    def generate(start: date, end_inclusive: date) -> GeneratedCalendar:
        if start > end_inclusive:
            raise ValueError("Calendar start must not be after end")
        construction_end = max(end_inclusive, start + timedelta(days=1))
        calendar = xcals.get_calendar("XSHG", start=str(start), end=str(construction_end))
        requested_start = pd.Timestamp(start)
        requested_end = pd.Timestamp(end_inclusive)
        labels = calendar.sessions[
            (calendar.sessions >= requested_start) & (calendar.sessions <= requested_end)
        ]
        sessions = tuple(
            TradingSession(
                session_date=label.date(),
                open_at_utc=calendar.session_open(label).to_pydatetime().astimezone(UTC),
                close_at_utc=calendar.session_close(label).to_pydatetime().astimezone(UTC),
                is_early_close=False,
            )
            for label in labels
        )
        if not sessions:
            raise ValueError("Requested XSHG range contains no trading sessions")
        return GeneratedCalendar(
            calendar_key="XSHG",
            library_name="exchange_calendars",
            library_version=importlib.metadata.version("exchange-calendars"),
            coverage_start=start,
            coverage_end=end_inclusive,
            sessions=sessions,
        )
