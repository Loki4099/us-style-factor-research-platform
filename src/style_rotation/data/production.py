"""v0.24 production-current planning and quality gates.

This module deliberately contains no Product or research execution logic.  It
turns one market-and-instrument lane into an immutable refresh plan and assesses
the resulting canonical daily Bar revision before a current head may move.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal, Self

import pandas as pd
from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.revision.contracts import DatasetRevisionManifest
from style_rotation.data.revision.quality import RevisionQualityReport, assess_dataset_revision
from style_rotation.factor.library_contracts import StrictModel

ProductionLane = Literal[
    "us_stock_sp500",
    "us_etf_exact20",
    "cn_etf_style9_plus_star1",
    "cn_etf_industry6",
]
TOTAL_RETURN_COORDINATE_BASE_SESSIONS = 10


@dataclass(frozen=True, slots=True)
class ProductionLaneDefinition:
    lane: ProductionLane
    activation_channel: str
    research_source_channel: str
    market_key: str
    instrument_family: str


PRODUCTION_LANES: dict[ProductionLane, ProductionLaneDefinition] = {
    "us_stock_sp500": ProductionLaneDefinition(
        lane="us_stock_sp500",
        activation_channel="production_us_stock_sp500_current",
        research_source_channel="research_us_stock_sp500_historical",
        market_key="US",
        instrument_family="stock",
    ),
    "us_etf_exact20": ProductionLaneDefinition(
        lane="us_etf_exact20",
        activation_channel="production_us_etf_exact20",
        research_source_channel="research_us_etf_exact20",
        market_key="US",
        instrument_family="etf",
    ),
    "cn_etf_style9_plus_star1": ProductionLaneDefinition(
        lane="cn_etf_style9_plus_star1",
        activation_channel="production_cn_etf_style9_plus_star1",
        research_source_channel="research_cn_etf_style9_plus_star1",
        market_key="CN",
        instrument_family="etf",
    ),
    "cn_etf_industry6": ProductionLaneDefinition(
        lane="cn_etf_industry6",
        activation_channel="production_cn_etf_industry6",
        research_source_channel="research_cn_etf_industry6",
        market_key="CN",
        instrument_family="etf",
    ),
}


class ProductionRefreshSubject(StrictModel):
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    provider_key: Literal["yahoo_yfinance", "akshare_sina"] = "yahoo_yfinance"
    provider_symbol: str = Field(min_length=1)
    market_key: str = Field(pattern=r"^[A-Z][A-Z0-9_]{1,31}$")
    venue_mic: str = Field(min_length=1)
    currency: str = Field(min_length=3, max_length=3)
    calendar_key: str = Field(min_length=1)
    listing_valid_from: date
    listing_valid_to: date | None = None

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        if self.listing_valid_to is not None and self.listing_valid_to <= self.listing_valid_from:
            raise ValueError("production Listing validity interval is empty or reversed")
        if self.provider_symbol != self.provider_symbol.strip().upper():
            raise ValueError("production provider symbol must be normalized uppercase text")
        if self.currency != self.currency.upper():
            raise ValueError("production Listing currency must be uppercase")
        return self


class ProductionRefreshPlan(StrictModel):
    schema_version: Literal["v0.24.production_refresh_plan.v3"] = "v0.24.production_refresh_plan.v3"
    lane: ProductionLane
    activation_channel: str
    market_key: str
    instrument_family: str
    universe_definition_id: uuid.UUID
    membership_revision_id: uuid.UUID
    target_session: date
    coordinate_buffer_sessions: tuple[date, ...]
    asset_history_sessions: tuple[date, ...]
    subjects: tuple[ProductionRefreshSubject, ...]
    provider_contract_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    cleaning_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    calendar_revision_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_market_revision_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    expected_head_generation: int | None = Field(default=None, ge=1)
    knowledge_cutoff_at: datetime

    @model_validator(mode="after")
    def validate_plan(self) -> Self:
        lane = PRODUCTION_LANES[self.lane]
        if (
            self.activation_channel != lane.activation_channel
            or self.market_key != lane.market_key
            or self.instrument_family != lane.instrument_family
        ):
            raise ValueError("production plan lane identity is inconsistent")
        if self.knowledge_cutoff_at.tzinfo is None:
            raise ValueError("production knowledge cutoff must be timezone-aware")
        if not self.subjects or not self.asset_history_sessions:
            raise ValueError("production plan requires subjects and calendar sessions")
        if self.asset_history_sessions[-1] != self.target_session:
            raise ValueError("production plan must end on its target session")
        if tuple(sorted(set(self.asset_history_sessions))) != self.asset_history_sessions:
            raise ValueError("production plan calendar sessions must be unique and ordered")
        if (
            len(self.coordinate_buffer_sessions) != TOTAL_RETURN_COORDINATE_BASE_SESSIONS
            or tuple(sorted(set(self.coordinate_buffer_sessions)))
            != self.coordinate_buffer_sessions
            or self.coordinate_buffer_sessions[-1] >= self.asset_history_sessions[0]
        ):
            raise ValueError(
                "production total-return coordinate requires ten ordered earlier sessions"
            )
        identities = {(item.security_sid, item.listing_sid) for item in self.subjects}
        if len(identities) != len(self.subjects):
            raise ValueError("production plan contains duplicate Security/Listing subjects")
        if len({item.security_sid for item in self.subjects}) != len(self.subjects):
            raise ValueError("production plan contains multiple current Listings per Security")
        for subject in self.subjects:
            if subject.market_key != self.market_key:
                raise ValueError("production subject crosses its market lane")
            if not (
                subject.listing_valid_from <= self.target_session
                and (
                    subject.listing_valid_to is None
                    or self.target_session < subject.listing_valid_to
                )
            ):
                raise ValueError("production plan contains a non-current Listing")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))

    @property
    def acquisition_start(self) -> date:
        return self.coordinate_buffer_sessions[0]

    @property
    def calculation_sessions(self) -> tuple[date, ...]:
        return self.coordinate_buffer_sessions + self.asset_history_sessions

    @property
    def acquisition_end_exclusive(self) -> date:
        return self.target_session + timedelta(days=1)


@dataclass(frozen=True, slots=True)
class ProductionQualityFinding:
    severity: Literal["warning", "blocker"]
    reason_code: str
    security_sid: uuid.UUID | None = None
    listing_sid: uuid.UUID | None = None
    details: dict[str, object] | None = None


@dataclass(frozen=True, slots=True)
class ProductionEligibilityDecision:
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    is_current_member: bool
    is_quotable: bool
    is_tradable: bool
    freshness_state: Literal["fresh", "stale_within_policy", "blocked"]
    reason_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProductionQualityReport:
    plan_fingerprint: str
    revision_fingerprint: str
    status: Literal["passed", "blocked"]
    blocker_count: int
    warning_count: int
    common_revision_quality: RevisionQualityReport
    findings: tuple[ProductionQualityFinding, ...]
    eligibility: tuple[ProductionEligibilityDecision, ...]

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(asdict(self))


def build_production_refresh_plan(
    *,
    lane: ProductionLane,
    universe_definition_id: uuid.UUID,
    membership_revision_id: uuid.UUID,
    target_session: date,
    calendar_sessions: tuple[date, ...],
    asset_history_retention_sessions: int,
    subjects: tuple[ProductionRefreshSubject, ...],
    provider_contract_fingerprint: str,
    cleaning_fingerprint: str,
    calendar_revision_fingerprint: str,
    parent_market_revision_fingerprint: str | None,
    expected_head_generation: int | None,
    knowledge_cutoff_at: datetime,
) -> ProductionRefreshPlan:
    """Freeze an Asset-owned retention window; provider fetches may be incremental.

    Retention is an acquisition policy only.  It neither reads downstream
    factor/model lookbacks nor declares a Product configuration warmup-ready.
    """

    definition = PRODUCTION_LANES[lane]
    ordered_calendar = tuple(sorted(set(calendar_sessions)))
    try:
        target_ordinal = ordered_calendar.index(target_session)
    except ValueError as error:
        raise ValueError("production target is not in the bound calendar") from error
    if asset_history_retention_sessions < 2:
        raise ValueError("production Asset history retention must cover at least two sessions")
    first_ordinal = target_ordinal - asset_history_retention_sessions + 1
    coordinate_base_ordinal = first_ordinal - TOTAL_RETURN_COORDINATE_BASE_SESSIONS
    if coordinate_base_ordinal < 0:
        raise ValueError("bound calendar lacks the declared production history and coordinate base")
    return ProductionRefreshPlan(
        lane=lane,
        activation_channel=definition.activation_channel,
        market_key=definition.market_key,
        instrument_family=definition.instrument_family,
        universe_definition_id=universe_definition_id,
        membership_revision_id=membership_revision_id,
        target_session=target_session,
        coordinate_buffer_sessions=ordered_calendar[coordinate_base_ordinal:first_ordinal],
        asset_history_sessions=ordered_calendar[first_ordinal : target_ordinal + 1],
        subjects=tuple(sorted(subjects, key=lambda item: str(item.security_sid))),
        provider_contract_fingerprint=provider_contract_fingerprint,
        cleaning_fingerprint=cleaning_fingerprint,
        calendar_revision_fingerprint=calendar_revision_fingerprint,
        parent_market_revision_fingerprint=parent_market_revision_fingerprint,
        expected_head_generation=expected_head_generation,
        knowledge_cutoff_at=knowledge_cutoff_at,
    )


def assess_production_market_revision(
    *,
    plan: ProductionRefreshPlan,
    manifest: DatasetRevisionManifest,
    frame: pd.DataFrame,
    reviewed_history_states: tuple = (),
) -> ProductionQualityReport:
    """Apply common canonical checks plus current freshness/history/identity checks."""

    from style_rotation.data.reviewed_gaps import allowed_gap_sessions

    states = {r.security_sid: r for r in reviewed_history_states}
    if len(states) != len(reviewed_history_states) or set(states) - {
        s.security_sid for s in plan.subjects
    }:
        raise ValueError("reviewed_gap_scope_invalid")
    allowed = {
        sid: allowed_gap_sessions(
            ref,
            sessions=plan.asset_history_sessions,
            target_session=plan.target_session,
            known_at=plan.knowledge_cutoff_at,
        )
        for sid, ref in states.items()
    }
    common = assess_dataset_revision(manifest=manifest, frame=frame)
    findings: list[ProductionQualityFinding] = [
        ProductionQualityFinding(
            severity=item.severity,
            reason_code=item.reason_code,
            details=item.details,
        )
        for item in common.findings
    ]
    expected_security = {str(item.security_sid) for item in plan.subjects}
    observed_security = set(frame["security_sid"].astype(str))
    missing_security = expected_security - observed_security
    unexpected_security = observed_security - expected_security
    if missing_security or unexpected_security:
        findings.append(
            ProductionQualityFinding(
                "blocker",
                "production_population_mismatch",
                details={
                    "missing_security_sids": tuple(sorted(missing_security)),
                    "unexpected_security_sids": tuple(sorted(unexpected_security)),
                },
            )
        )

    frame = frame.copy()
    frame["session_date"] = pd.to_datetime(frame["session_date"], errors="raise").dt.date
    decisions: list[ProductionEligibilityDecision] = []
    for subject in plan.subjects:
        rows = frame.loc[frame["listing_sid"].astype(str) == str(subject.listing_sid)]
        reason_codes: list[str] = []
        nontradable_reason_codes: list[str] = []
        if rows.empty:
            reason_codes.append("missing_current_listing_history")
        else:
            mapped_security = set(rows["security_sid"].astype(str))
            if mapped_security != {str(subject.security_sid)}:
                reason_codes.append("listing_security_identity_mismatch")
            if set(rows["currency"].astype(str)) != {subject.currency}:
                reason_codes.append("listing_currency_mismatch")
            observed = set(rows["session_date"])
            # Completeness is judged only over the objective Listing-valid part
            # of the Asset retention window, never over a downstream lookback.
            required = {
                session
                for session in plan.asset_history_sessions
                if session >= subject.listing_valid_from
                and (subject.listing_valid_to is None or session < subject.listing_valid_to)
            }
            if plan.target_session not in observed:
                reason_codes.append("latest_completed_session_missing")
            missing_required = required - observed
            if missing_required and plan.market_key == "CN":
                coverage_ratio = (len(required) - len(missing_required)) / len(required)
                if coverage_ratio < 0.95:
                    reason_codes.append("insufficient_cn_listing_history_coverage")
                else:
                    findings.append(
                        ProductionQualityFinding(
                            "warning",
                            "cn_listing_history_has_explicit_nontrading_gaps",
                            security_sid=subject.security_sid,
                            listing_sid=subject.listing_sid,
                            details={
                                "missing_session_count": len(missing_required),
                                "required_session_count": len(required),
                                "coverage_ratio": coverage_ratio,
                            },
                        )
                    )
            elif missing_required:
                if missing_required <= allowed.get(subject.security_sid, frozenset()):
                    evidence = states[subject.security_sid]
                    findings.append(
                        ProductionQualityFinding(
                            "warning",
                            "reviewed_historical_price_gap",
                            subject.security_sid,
                            subject.listing_sid,
                            dict(
                                missing_sessions=tuple(sorted(missing_required)),
                                status_revision_id=evidence.source_revision_id,
                                status_fingerprint=evidence.source_fingerprint,
                                knowledge_cutoff=evidence.knowledge_cutoff,
                                historical_rows_filled=False,
                            ),
                        )
                    )
                else:
                    reason_codes.append("incomplete_listing_history_in_asset_retention_window")
            if plan.market_key == "CN" and plan.target_session in observed:
                latest = rows.loc[rows["session_date"] == plan.target_session]
                latest_volume = pd.to_numeric(
                    latest["volume_provider_split_normalized"], errors="coerce"
                )
                if latest_volume.empty or latest_volume.isna().any() or (latest_volume <= 0).any():
                    nontradable_reason_codes.append("latest_cn_session_zero_volume_or_suspended")
                    findings.append(
                        ProductionQualityFinding(
                            "warning",
                            "latest_cn_session_is_quotable_but_not_tradable",
                            security_sid=subject.security_sid,
                            listing_sid=subject.listing_sid,
                        )
                    )
        if subject.venue_mic == "UNRESOLVED":
            reason_codes.append("current_venue_unresolved")
        if reason_codes:
            findings.append(
                ProductionQualityFinding(
                    "warning",
                    "production_subject_explicitly_excluded",
                    security_sid=subject.security_sid,
                    listing_sid=subject.listing_sid,
                    details={"reason_codes": tuple(reason_codes)},
                )
            )
        decisions.append(
            ProductionEligibilityDecision(
                security_sid=subject.security_sid,
                listing_sid=subject.listing_sid,
                is_current_member=True,
                is_quotable=not reason_codes,
                is_tradable=not reason_codes and not nontradable_reason_codes,
                freshness_state="fresh" if not reason_codes else "blocked",
                reason_codes=tuple((*reason_codes, *nontradable_reason_codes)),
            )
        )
    eligible_security = {
        item.security_sid for item in decisions if item.freshness_state != "blocked"
    }
    if not eligible_security:
        findings.append(
            ProductionQualityFinding(
                "blocker",
                "production_population_has_no_eligible_security",
            )
        )
    if plan.lane == "us_etf_exact20":
        benchmark = next(
            (item for item in plan.subjects if item.provider_symbol == "SPY"),
            None,
        )
        if benchmark is None or benchmark.security_sid not in eligible_security:
            findings.append(
                ProductionQualityFinding(
                    "blocker",
                    "production_spy_benchmark_not_eligible",
                )
            )
    if plan.lane == "cn_etf_style9_plus_star1":
        benchmark = next(
            (item for item in plan.subjects if item.provider_symbol == "SH510300"),
            None,
        )
        if benchmark is None or benchmark.security_sid not in eligible_security:
            findings.append(
                ProductionQualityFinding(
                    "blocker",
                    "production_cn_510300_benchmark_not_eligible",
                )
            )
    blocker_count = sum(item.severity == "blocker" for item in findings)
    warning_count = sum(item.severity == "warning" for item in findings)
    return ProductionQualityReport(
        plan_fingerprint=plan.fingerprint,
        revision_fingerprint=manifest.revision_fingerprint,
        status="blocked" if blocker_count else "passed",
        blocker_count=blocker_count,
        warning_count=warning_count,
        common_revision_quality=common,
        findings=tuple(findings),
        eligibility=tuple(decisions),
    )


def latest_safe_completed_session(
    *,
    session_closes: tuple[tuple[date, datetime], ...],
    now: datetime,
    safe_delay_minutes: int,
) -> date:
    """Use the bound calendar's real close timestamps, including early closes."""

    if now.tzinfo is None or safe_delay_minutes < 0:
        raise ValueError("production scheduler requires an aware clock and nonnegative delay")
    safe = [
        session
        for session, close_at in session_closes
        if close_at.tzinfo is not None
        and now.astimezone(UTC) >= close_at.astimezone(UTC) + timedelta(minutes=safe_delay_minutes)
    ]
    if not safe:
        raise ValueError("no calendar session is safely complete")
    return max(safe)
