from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import StrictModel

_POLICY_RELATIVE_PATH = Path(
    "v0.23/policies/daily_refresh_availability.v0.23.0.json"
)


def _default_policy_path() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / _POLICY_RELATIVE_PATH
        if candidate.is_file():
            return candidate
    raise RuntimeError(f"daily refresh policy was not found: {_POLICY_RELATIVE_PATH}")


DEFAULT_DAILY_REFRESH_POLICY_PATH = _default_policy_path()


class SeriesAvailabilityPolicy(StrictModel):
    input_key: str = Field(min_length=1)
    source_kind: Literal["market", "rate", "context", "membership"]
    join_rule: Literal["exact_xnys_session", "available_session_asof", "asof_membership"]
    publication_lag_xnys_sessions: int = Field(ge=0)
    staleness_xnys_sessions: int | None = Field(default=None, ge=0)
    staleness_calendar_days: int | None = Field(default=None, ge=0)
    forward_fill: bool
    synthetic_fill: bool

    @model_validator(mode="after")
    def validate_staleness_axis(self) -> Self:
        session_based = self.staleness_xnys_sessions is not None
        calendar_based = self.staleness_calendar_days is not None
        if session_based == calendar_based:
            raise ValueError("availability policy requires exactly one staleness axis")
        if self.synthetic_fill:
            raise ValueError("v0.23 daily refresh forbids synthetic availability fills")
        return self


class DailyRefreshAvailabilityPolicy(StrictModel):
    schema_version: Literal["v0.23.daily_refresh_availability.v1"]
    policy_version: int = Field(ge=1)
    status: Literal["wp0_frozen"]
    timezone: Literal["America/New_York"]
    safe_delay_after_close_minutes: int = Field(ge=0)
    retry_deadline_local: str = Field(pattern=r"^\d{2}:\d{2}$")
    decision_grace_deadline_local: str = Field(pattern=r"^\d{2}:\d{2}$")
    daily_market_overlap_sessions: int = Field(ge=1)
    corporate_action_lookback_calendar_days: int = Field(ge=1)
    recent_reconciliation_cadence: Literal["weekly"]
    full_logical_audit_cadence: Literal["monthly"]
    full_history_network_policy: Literal["explicit_operator_only"]
    membership_review_cadence: Literal["weekly"]
    membership_max_staleness_calendar_days: int = Field(ge=1)
    calendar_future_horizon_months: int = Field(ge=12)
    schedule_rollover_minimum_horizon_months: int = Field(ge=12)
    max_assets_per_partition_bucket: int = Field(ge=1, le=64)
    availability: tuple[SeriesAvailabilityPolicy, ...]

    @model_validator(mode="after")
    def validate_policy(self) -> Self:
        keys = [item.input_key for item in self.availability]
        if len(set(keys)) != len(keys):
            raise ValueError("daily refresh availability keys must be unique")
        required = {
            "SPY.close_raw",
            "RSP.close_raw",
            "VIX.close_raw",
            "FRED.DGS10",
            "FRED.DGS3MO",
            "FRED.DGS2",
            "SP500.membership",
        }
        missing = sorted(required - set(keys))
        if missing:
            raise ValueError(f"daily refresh policy is missing required inputs: {missing}")
        if self.retry_deadline_local != self.decision_grace_deadline_local:
            raise ValueError("retry and next-open decision grace deadlines must agree")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


class RefreshCycleIdentity(StrictModel):
    dataset_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]+$")
    target_session: date
    refresh_scope_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    provider_contract_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    cleaning_version_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    calendar_version_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


class RefreshGenerationIdentity(StrictModel):
    cycle: RefreshCycleIdentity
    refresh_mode: Literal["normal", "late_revision", "reconciliation", "backfill"]
    parent_revision_fingerprint: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    generation_ordinal: int = Field(ge=1)
    reconciliation_request_key: str | None = None

    @model_validator(mode="after")
    def validate_generation(self) -> Self:
        if self.refresh_mode == "reconciliation" and not self.reconciliation_request_key:
            raise ValueError("reconciliation generation requires a request key")
        if self.refresh_mode != "reconciliation" and self.reconciliation_request_key is not None:
            raise ValueError("only reconciliation generations may use a request key")
        if self.generation_ordinal > 1 and self.parent_revision_fingerprint is None:
            raise ValueError("successor generations require a parent revision")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


def load_daily_refresh_policy(
    path: Path = DEFAULT_DAILY_REFRESH_POLICY_PATH,
) -> DailyRefreshAvailabilityPolicy:
    return DailyRefreshAvailabilityPolicy.model_validate_json(path.read_text(encoding="utf-8"))
