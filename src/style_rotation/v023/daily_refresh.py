from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from typing import Literal, Protocol, Self
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import StrictModel
from style_rotation.v023.daily_refresh_contracts import (
    DailyRefreshAvailabilityPolicy,
    RefreshCycleIdentity,
    RefreshGenerationIdentity,
)


class RefreshStage(StrEnum):
    PLANNED = "planned"
    ACQUIRING = "acquiring"
    CLEANING = "cleaning"
    QUALITY = "quality"
    GATING = "gating"
    ACTIVATING = "activating"
    PRODUCT_REFRESH = "product_refresh"
    COMPLETED = "completed"
    FAILED = "failed"


_NEXT_STAGES: dict[RefreshStage, frozenset[RefreshStage]] = {
    RefreshStage.PLANNED: frozenset({RefreshStage.ACQUIRING, RefreshStage.FAILED}),
    RefreshStage.ACQUIRING: frozenset({RefreshStage.CLEANING, RefreshStage.FAILED}),
    RefreshStage.CLEANING: frozenset({RefreshStage.QUALITY, RefreshStage.FAILED}),
    RefreshStage.QUALITY: frozenset({RefreshStage.GATING, RefreshStage.FAILED}),
    RefreshStage.GATING: frozenset({RefreshStage.ACTIVATING, RefreshStage.FAILED}),
    RefreshStage.ACTIVATING: frozenset(
        {RefreshStage.PRODUCT_REFRESH, RefreshStage.COMPLETED, RefreshStage.FAILED}
    ),
    RefreshStage.PRODUCT_REFRESH: frozenset(
        {RefreshStage.COMPLETED, RefreshStage.FAILED}
    ),
    RefreshStage.COMPLETED: frozenset(),
    RefreshStage.FAILED: frozenset(),
}


class RefreshSubject(StrictModel):
    subject_key: str = Field(min_length=1)
    subject_type: Literal["security", "series", "membership", "calendar"]
    provider_key: str = Field(min_length=1)
    provider_symbol: str = Field(min_length=1)
    provider_symbol_valid_from: date | None = None
    provider_symbol_valid_to: date | None = None
    cold_start: date
    required_history_sessions: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_symbol_interval(self) -> Self:
        if (
            self.provider_symbol_valid_from is not None
            and self.provider_symbol_valid_to is not None
            and self.provider_symbol_valid_from > self.provider_symbol_valid_to
        ):
            raise ValueError("provider symbol validity interval is reversed")
        return self


class RefreshScopeSnapshot(StrictModel):
    schema_version: Literal["v0.23.refresh_scope_snapshot.v1"] = (
        "v0.23.refresh_scope_snapshot.v1"
    )
    dataset_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]+$")
    asset_domain: Literal["stock", "etf", "reference", "context", "mixed"]
    subjects: tuple[RefreshSubject, ...]
    availability_policy_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    provider_contract_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    cleaning_version_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    calendar_version_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if not self.subjects:
            raise ValueError("refresh scope requires at least one subject")
        identities = [
            (item.subject_key, item.provider_symbol, item.provider_symbol_valid_from)
            for item in self.subjects
        ]
        if len(set(identities)) != len(identities):
            raise ValueError("refresh scope contains duplicate subject symbol intervals")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))

    def cycle(self, target_session: date) -> RefreshCycleIdentity:
        return RefreshCycleIdentity(
            dataset_key=self.dataset_key,
            target_session=target_session,
            refresh_scope_fingerprint=self.fingerprint,
            provider_contract_fingerprint=self.provider_contract_fingerprint,
            cleaning_version_fingerprint=self.cleaning_version_fingerprint,
            calendar_version_fingerprint=self.calendar_version_fingerprint,
        )


class AcquisitionSlice(StrictModel):
    subject_key: str
    provider_key: str
    provider_symbol: str
    start: date
    end_exclusive: date
    mode: Literal["incremental", "cold_start"]


class DailyRefreshPlan(StrictModel):
    cycle: RefreshCycleIdentity
    generation: RefreshGenerationIdentity
    acquisition_slices: tuple[AcquisitionSlice, ...]
    network_request_count: int = Field(ge=0)
    dry_run: bool


class ProviderFetchRequest(StrictModel):
    subject_key: str
    provider_symbol: str
    start: date
    end_exclusive: date
    request_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")


class ProviderRawResponse(StrictModel):
    payload: bytes
    requested_at: datetime
    fetched_at: datetime
    as_of_at: datetime
    response_metadata: dict[str, object]
    parser_version: str

    @model_validator(mode="after")
    def validate_times(self) -> Self:
        if self.requested_at.tzinfo is None or self.fetched_at.tzinfo is None:
            raise ValueError("provider response timestamps must be timezone-aware")
        if self.fetched_at < self.requested_at:
            raise ValueError("provider response fetched_at precedes requested_at")
        return self


class DailySeriesProvider(Protocol):
    provider_key: str
    contract_fingerprint: str

    def fetch(self, request: ProviderFetchRequest) -> ProviderRawResponse: ...


class RefreshStateMachine:
    @staticmethod
    def transition(current: RefreshStage, target: RefreshStage) -> RefreshStage:
        if target not in _NEXT_STAGES[current]:
            raise ValueError(f"invalid refresh transition: {current.value} -> {target.value}")
        return target


def due_target_sessions(
    sessions: Iterable[date],
    *,
    last_completed_session: date | None,
    now: datetime,
    policy: DailyRefreshAvailabilityPolicy,
) -> tuple[date, ...]:
    """Return every closed XNYS session that still needs one logical cycle.

    The calendar is an explicit immutable input, so weekends, holidays and DST
    never need to be guessed by the scheduler.
    """
    if now.tzinfo is None:
        raise ValueError("scheduler clock must be timezone-aware")
    local_now = now.astimezone(ZoneInfo(policy.timezone))
    safe_after = timedelta(minutes=policy.safe_delay_after_close_minutes)
    due: list[date] = []
    for session in sorted(set(sessions)):
        if last_completed_session is not None and session <= last_completed_session:
            continue
        safe_at = datetime.combine(session, time(16, 0), ZoneInfo(policy.timezone)) + safe_after
        if local_now >= safe_at:
            due.append(session)
    return tuple(due)


def plan_incremental_refresh(
    scope: RefreshScopeSnapshot,
    *,
    target_session: date,
    watermarks: dict[str, date],
    policy: DailyRefreshAvailabilityPolicy,
    parent_revision_fingerprint: str | None = None,
    generation_ordinal: int = 1,
    refresh_mode: Literal[
        "normal", "late_revision", "reconciliation", "backfill"
    ] = "normal",
    reconciliation_request_key: str | None = None,
    dry_run: bool = True,
) -> DailyRefreshPlan:
    cycle = scope.cycle(target_session)
    generation = RefreshGenerationIdentity(
        cycle=cycle,
        refresh_mode=refresh_mode,
        parent_revision_fingerprint=parent_revision_fingerprint,
        generation_ordinal=generation_ordinal,
        reconciliation_request_key=reconciliation_request_key,
    )
    end_exclusive = target_session + timedelta(days=1)
    slices: list[AcquisitionSlice] = []
    for subject in scope.subjects:
        watermark = watermarks.get(subject.subject_key)
        if watermark is None:
            start = subject.cold_start
            mode: Literal["incremental", "cold_start"] = "cold_start"
        else:
            start = watermark - timedelta(
                days=max(1, policy.daily_market_overlap_sessions * 2)
            )
            start = max(start, subject.cold_start)
            mode = "incremental"
        slices.append(
            AcquisitionSlice(
                subject_key=subject.subject_key,
                provider_key=subject.provider_key,
                provider_symbol=subject.provider_symbol,
                start=start,
                end_exclusive=end_exclusive,
                mode=mode,
            )
        )
    return DailyRefreshPlan(
        cycle=cycle,
        generation=generation,
        acquisition_slices=tuple(slices),
        network_request_count=len(slices),
        dry_run=dry_run,
    )


def provider_request(acquisition: AcquisitionSlice) -> ProviderFetchRequest:
    document = acquisition.model_dump(mode="json")
    return ProviderFetchRequest(
        subject_key=acquisition.subject_key,
        provider_symbol=acquisition.provider_symbol,
        start=acquisition.start,
        end_exclusive=acquisition.end_exclusive,
        request_fingerprint=sha256_hexdigest(document),
    )


def utc_now() -> datetime:
    return datetime.now(UTC)
