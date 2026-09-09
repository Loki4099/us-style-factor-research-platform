from __future__ import annotations

from datetime import date
from typing import Literal, Self

from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import StrictModel


class DailyRefreshAvailabilityPolicy(StrictModel):
    """Operational refresh settings, not a parallel data contract.

    Dataset identity, availability, and fill semantics belong to the v0.24 Data
    Contract.  This object contains only scheduler and acquisition-window knobs.
    """

    schema_version: Literal["migratory_bird.daily_refresh_operations.v1"]
    timezone: Literal["America/New_York", "Asia/Shanghai"]
    safe_delay_after_close_minutes: int = Field(ge=0)
    daily_market_overlap_sessions: int = Field(ge=1)
    production_history_retention_sessions: int = Field(ge=2)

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
    market_key: Literal["US", "CN"] = "US",
) -> DailyRefreshAvailabilityPolicy:
    if market_key == "CN":
        return DailyRefreshAvailabilityPolicy(
            schema_version="migratory_bird.daily_refresh_operations.v1",
            timezone="Asia/Shanghai",
            safe_delay_after_close_minutes=120,
            daily_market_overlap_sessions=10,
            production_history_retention_sessions=1262,
        )
    return DailyRefreshAvailabilityPolicy(
        schema_version="migratory_bird.daily_refresh_operations.v1",
        timezone="America/New_York",
        safe_delay_after_close_minutes=150,
        daily_market_overlap_sessions=10,
        # This is an Asset-layer retention/acquisition window.  It deliberately
        # does not promise that any Product configuration is warmup-ready.
        production_history_retention_sessions=1262,
    )
