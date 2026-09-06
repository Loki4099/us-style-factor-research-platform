"""The single v0.24 Asset Pool interface for every downstream consumer."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from sqlalchemy import Engine, and_, select
from sqlalchemy.engine import Connection

from style_rotation.config.current_release import current_contract_component_sha256
from style_rotation.data.revision.reader import (
    DatasetReadRequest,
    DatasetRevisionReader,
)
from style_rotation.persistence.v024_schema import V024_METADATA

AssetPoolProfile = Literal["research_backtest", "production_current"]

_HEAD = V024_METADATA.tables["data.asset_pool_head"]
_RELEASE = V024_METADATA.tables["data.asset_pool_release"]
_GATE = V024_METADATA.tables["data.quality_gate_assessment"]
_UNIVERSE = V024_METADATA.tables["catalog.universe_definition"]
_MEMBERSHIP_REVISION = V024_METADATA.tables["data.membership_revision"]
_BINDING = V024_METADATA.tables["data.asset_pool_data_binding"]
_REVISION = V024_METADATA.tables["data.dataset_revision"]
_ASSESSMENT = V024_METADATA.tables["data.dataset_quality_assessment"]
_RESEARCH_ELIGIBILITY = V024_METADATA.tables["data.research_eligibility_interval"]
_PRODUCTION_ELIGIBILITY = V024_METADATA.tables["data.production_eligibility_snapshot"]
_SECURITY = V024_METADATA.tables["catalog.security"]
_LISTING = V024_METADATA.tables["catalog.listing"]
_LIFECYCLE = V024_METADATA.tables["catalog.security_lifecycle_event"]
_DEPENDENCY = V024_METADATA.tables["lineage.artifact_dependency"]
_IMPORT = V024_METADATA.tables["data.qualified_import_snapshot"]


@dataclass(frozen=True, slots=True)
class AssetPoolDatasetBinding:
    dataset_role: str
    data_category: str
    dataset_key: str
    dataset_revision_id: uuid.UUID
    revision_fingerprint: str
    quality_assessment_id: uuid.UUID
    coverage_start: date
    coverage_end: date


@dataclass(frozen=True, slots=True)
class AssetPoolEligibility:
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    security_key: str
    name: str
    asset_class: str
    instrument_type: str
    venue_mic: str
    currency: str
    calendar_key: str
    effective_from: date | None
    effective_to: date | None
    observed_at: datetime | None
    eligible: bool
    reason_codes: tuple[str, ...]
    is_member: bool = True
    is_warmup_ready: bool = True
    is_selectable: bool = True
    is_tradable: bool = True
    valuation_state: str = "system_total_return_close_available"

    @property
    def selection_eligible(self) -> bool:
        """Whether this exact interval may enter a new research position."""

        return self.eligible and self.is_member and self.is_warmup_ready and self.is_selectable


@dataclass(frozen=True, slots=True)
class AssetPoolLifecycleEvent:
    lifecycle_event_id: uuid.UUID
    lifecycle_revision_id: uuid.UUID
    security_sid: uuid.UUID
    event_type: str
    known_at: datetime
    effective_session: date
    last_trading_session: date | None
    settlement_session: date | None
    settlement_document: dict[str, object] | None
    evidence_fingerprint: str


@dataclass(frozen=True, slots=True)
class ResolvedAssetPool:
    asset_pool_revision_id: uuid.UUID
    profile: AssetPoolProfile
    activation_channel: str
    head_generation: int | None
    universe_definition_id: uuid.UUID
    universe_key: str
    membership_mode: str
    membership_revision_id: uuid.UUID
    data_binding_set_id: uuid.UUID
    quality_gate_id: uuid.UUID
    knowledge_cutoff_at: datetime
    coverage_start: date
    coverage_end: date
    release_fingerprint: str
    bindings: tuple[AssetPoolDatasetBinding, ...]
    eligibility: tuple[AssetPoolEligibility, ...]
    lifecycle_events: tuple[AssetPoolLifecycleEvent, ...] = ()

    @property
    def eligible_security_sids(self) -> frozenset[uuid.UUID]:
        return frozenset(item.security_sid for item in self.eligibility if item.eligible)

    @property
    def excluded_security_sids(self) -> frozenset[uuid.UUID]:
        return frozenset(item.security_sid for item in self.eligibility if not item.eligible)

    def binding(self, role: str) -> AssetPoolDatasetBinding:
        matches = tuple(item for item in self.bindings if item.dataset_role == role)
        if len(matches) != 1:
            raise LookupError(f"Asset Pool does not bind exactly one Dataset role: {role}")
        return matches[0]


@dataclass(frozen=True, slots=True)
class AssetPoolValuationViews:
    """Two projections of one quality-passed valuation Dataset revision.

    ``selection`` contains rows inside the exact eligibility intervals and is
    the only view exposed to Factor, Signal, Model and Strategy computation.
    ``execution`` contains rows for every Security that is eligible at any
    point in the pinned pool, so an already-held Security can still be valued
    and sold after it leaves the selectable universe. The Model target builder
    may also read this projection for outcome prices only; it never turns those
    post-membership rows into features or selectable observations.
    """

    selection: pd.DataFrame
    execution: pd.DataFrame


@dataclass(frozen=True, slots=True)
class ActiveAssetPool:
    """Small public catalog projection of one quality-passed active Pool."""

    asset_pool_revision_id: uuid.UUID
    profile: AssetPoolProfile
    activation_channel: str
    universe_key: str
    membership_mode: str
    coverage_start: date
    coverage_end: date
    eligible_security_count: int
    release_fingerprint: str
    generation: int


class AssetPoolService:
    """Resolve, pin and read one exact gated Asset Pool release.

    Research and production share this interface, but never share admission
    state: the profile, gate and every bound Dataset assessment must agree.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._dataset_reader = DatasetRevisionReader(
            engine,
            data_contract_sha256=current_contract_component_sha256("data_contracts"),
        )

    def list_active(
        self,
        *,
        profile: AssetPoolProfile | None = None,
    ) -> tuple[ActiveAssetPool, ...]:
        """List active heads that still pass the exact Asset Pool gate.

        The count is an observation of the pinned release, never an admission
        rule or an expected fixed universe size.
        """

        with self._engine.connect() as connection:
            query = select(_HEAD.c.usage_profile, _HEAD.c.activation_channel).order_by(
                _HEAD.c.usage_profile,
                _HEAD.c.activation_channel,
            )
            if profile is not None:
                query = query.where(_HEAD.c.usage_profile == profile)
            heads = tuple(connection.execute(query).mappings())
        active: list[ActiveAssetPool] = []
        for head in heads:
            resolved = self.resolve(
                profile=head["usage_profile"],
                activation_channel=str(head["activation_channel"]),
            )
            if resolved.head_generation is None:
                raise ValueError("active Asset Pool is missing its head generation")
            active.append(
                ActiveAssetPool(
                    asset_pool_revision_id=resolved.asset_pool_revision_id,
                    profile=resolved.profile,
                    activation_channel=resolved.activation_channel,
                    universe_key=resolved.universe_key,
                    membership_mode=resolved.membership_mode,
                    coverage_start=resolved.coverage_start,
                    coverage_end=resolved.coverage_end,
                    eligible_security_count=len(resolved.eligible_security_sids),
                    release_fingerprint=resolved.release_fingerprint,
                    generation=resolved.head_generation,
                )
            )
        return tuple(active)

    def resolve(
        self,
        *,
        profile: AssetPoolProfile,
        activation_channel: str,
        asset_pool_revision_id: uuid.UUID | None = None,
    ) -> ResolvedAssetPool:
        with self._engine.connect() as connection:
            if asset_pool_revision_id is None:
                release = (
                    connection.execute(
                        select(_HEAD, _RELEASE)
                        .join(
                            _RELEASE,
                            _RELEASE.c.asset_pool_revision_id
                            == _HEAD.c.asset_pool_revision_id,
                        )
                        .where(
                            and_(
                                _HEAD.c.usage_profile == profile,
                                _HEAD.c.activation_channel == activation_channel,
                            )
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
                generation = None if release is None else int(release["generation"])
            else:
                release = (
                    connection.execute(
                        select(_RELEASE).where(
                            and_(
                                _RELEASE.c.asset_pool_revision_id
                                == asset_pool_revision_id,
                                _RELEASE.c.usage_profile == profile,
                                _RELEASE.c.activation_channel == activation_channel,
                            )
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
                generation = None
            if release is None:
                raise LookupError(
                    f"no {profile} Asset Pool release for {activation_channel}"
                )
            release_id = release["asset_pool_revision_id"]
            gate = (
                connection.execute(
                    select(_GATE).where(_GATE.c.quality_gate_id == release["quality_gate_id"])
                )
                .mappings()
                .one()
            )
            if (
                gate["asset_pool_revision_id"] != release_id
                or gate["usage_profile"] != profile
                or gate["admission_status"] != "passed"
                or int(gate["blocker_count"]) != 0
            ):
                raise ValueError("Asset Pool release does not have an exact passing profile gate")
            universe = (
                connection.execute(
                    select(
                        _UNIVERSE.c.universe_key,
                        _UNIVERSE.c.membership_mode,
                        _MEMBERSHIP_REVISION.c.membership_revision_id,
                    )
                    .select_from(
                        _UNIVERSE.join(
                            _MEMBERSHIP_REVISION,
                            _MEMBERSHIP_REVISION.c.universe_definition_id
                            == _UNIVERSE.c.universe_definition_id,
                        )
                    )
                    .where(
                        and_(
                            _UNIVERSE.c.universe_definition_id
                            == release["universe_definition_id"],
                            _MEMBERSHIP_REVISION.c.membership_revision_id
                            == release["membership_revision_id"],
                        )
                    )
                )
                .mappings()
                .one()
            )
            bindings = tuple(
                connection.execute(
                    select(
                        _BINDING.c.dataset_role,
                        _BINDING.c.data_category,
                        _BINDING.c.dataset_key,
                        _BINDING.c.dataset_revision_id,
                        _BINDING.c.quality_assessment_id,
                        _BINDING.c.usage_profile,
                        _REVISION.c.revision_fingerprint,
                        _REVISION.c.coverage_start,
                        _REVISION.c.coverage_end,
                        _ASSESSMENT.c.usage_profile.label("assessment_profile"),
                        _ASSESSMENT.c.admission_status,
                        _ASSESSMENT.c.blocker_count,
                    )
                    .select_from(
                        _BINDING.join(
                            _REVISION,
                            _REVISION.c.dataset_revision_id
                            == _BINDING.c.dataset_revision_id,
                        ).join(
                            _ASSESSMENT,
                            _ASSESSMENT.c.quality_assessment_id
                            == _BINDING.c.quality_assessment_id,
                        )
                    )
                    .where(
                        _BINDING.c.data_binding_set_id == release["data_binding_set_id"]
                    )
                    .order_by(_BINDING.c.dataset_role)
                ).mappings()
            )
            if not bindings:
                raise ValueError("Asset Pool release has no Dataset bindings")
            invalid_bindings = [
                row
                for row in bindings
                if row["usage_profile"] != profile
                or row["assessment_profile"] != profile
                or row["admission_status"] != "passed"
                or int(row["blocker_count"]) != 0
            ]
            if invalid_bindings:
                raise ValueError("Asset Pool binding does not have exact passing profile quality")
            eligibility = self._eligibility(
                connection,
                profile=profile,
                release_id=release_id,
                quality_gate_id=release["quality_gate_id"],
            )
            lifecycle_events = (
                self._lifecycle_events(
                    connection,
                    membership_revision_id=release["membership_revision_id"],
                )
                if profile == "research_backtest"
                else ()
            )
        return ResolvedAssetPool(
            asset_pool_revision_id=release_id,
            profile=profile,
            activation_channel=activation_channel,
            head_generation=generation,
            universe_definition_id=release["universe_definition_id"],
            universe_key=str(universe["universe_key"]),
            membership_mode=str(universe["membership_mode"]),
            membership_revision_id=release["membership_revision_id"],
            data_binding_set_id=release["data_binding_set_id"],
            quality_gate_id=release["quality_gate_id"],
            knowledge_cutoff_at=release["knowledge_cutoff_at"],
            coverage_start=release["coverage_start"],
            coverage_end=release["coverage_end"],
            release_fingerprint=str(release["release_fingerprint"]),
            bindings=tuple(
                AssetPoolDatasetBinding(
                    dataset_role=str(row["dataset_role"]),
                    data_category=str(row["data_category"]),
                    dataset_key=str(row["dataset_key"]),
                    dataset_revision_id=row["dataset_revision_id"],
                    revision_fingerprint=str(row["revision_fingerprint"]),
                    quality_assessment_id=row["quality_assessment_id"],
                    coverage_start=row["coverage_start"],
                    coverage_end=row["coverage_end"],
                )
                for row in bindings
            ),
            eligibility=eligibility,
            lifecycle_events=lifecycle_events,
        )

    def load_dataset(
        self,
        pool: ResolvedAssetPool,
        *,
        role: str,
        data_root: Path,
        enforce_eligibility: bool = True,
        start: date | None = None,
        end: date | None = None,
        columns: tuple[str, ...] | None = None,
    ) -> pd.DataFrame:
        """Read one bounded slice of an exact revision through the Asset Pool."""

        binding = pool.binding(role)
        requested_start = start or binding.coverage_start
        requested_end = end or binding.coverage_end
        if (
            requested_start < binding.coverage_start
            or requested_end > binding.coverage_end
        ):
            raise ValueError("Asset Pool Dataset read escapes the bound revision coverage")
        bounded_request = start is not None or end is not None or columns is not None
        subject_keys: tuple[str, ...] = ()
        if bounded_request and role == "valuation_market":
            subject_keys = tuple(sorted({str(item.listing_sid) for item in pool.eligibility}))
        elif bounded_request and role == "calendar":
            subject_keys = tuple(sorted({item.calendar_key for item in pool.eligibility}))
        reference_security_sid: uuid.UUID | None = None
        if role in {"benchmark_market", "equal_weight_benchmark"}:
            security_key = "v024:spy" if role == "benchmark_market" else "v024:rsp"
            with self._engine.connect() as connection:
                security_sids = tuple(
                    connection.scalars(
                        select(_SECURITY.c.security_sid).where(
                            _SECURITY.c.security_key == security_key
                        )
                    )
                )
                listing_sids = tuple(
                    connection.scalars(
                        select(_LISTING.c.listing_sid).where(
                            _LISTING.c.security_sid.in_(security_sids)
                        )
                    )
                )
            if len(security_sids) != 1 or len(listing_sids) != 1:
                raise ValueError(f"Asset Pool reference role cannot resolve once: {role}")
            reference_security_sid = security_sids[0]
            subject_keys = (str(listing_sids[0]),)
        projected_columns = columns
        if columns is not None and (
            enforce_eligibility
            or role in {"benchmark_market", "equal_weight_benchmark", "valuation_market"}
        ):
            projected_columns = tuple(dict.fromkeys((*columns, "security_sid")))
        frame = self._dataset_reader.read(
            dataset_revision_id=binding.dataset_revision_id,
            revision_fingerprint=binding.revision_fingerprint,
            data_root=data_root,
            request=DatasetReadRequest(
                start=requested_start,
                end=requested_end,
                subject_keys=subject_keys,
                columns=projected_columns,
            ),
        ).frame
        if role in {"benchmark_market", "equal_weight_benchmark"}:
            if reference_security_sid is None or "security_sid" not in frame.columns:
                raise ValueError(f"Asset Pool reference role cannot resolve once: {role}")
            frame = frame.loc[
                frame["security_sid"].astype(str).eq(str(reference_security_sid))
            ].copy()
            if frame.empty:
                raise ValueError(f"Asset Pool reference role has no rows: {role}")
        if not enforce_eligibility or role != "valuation_market":
            return frame
        return _apply_eligibility(pool, frame)

    def load_valuation_views(
        self,
        pool: ResolvedAssetPool,
        *,
        data_root: Path,
        start: date | None = None,
        end: date | None = None,
        columns: tuple[str, ...] | None = None,
    ) -> AssetPoolValuationViews:
        """Load one valuation revision once and derive its two legal views."""

        frame = self.load_dataset(
            pool,
            role="valuation_market",
            data_root=data_root,
            enforce_eligibility=False,
            start=start,
            end=end,
            columns=columns,
        )
        execution = _apply_pool_population(pool, frame)
        return AssetPoolValuationViews(
            selection=_apply_eligibility(pool, execution),
            execution=execution,
        )

    @staticmethod
    def _eligibility(
        connection: Connection,
        *,
        profile: AssetPoolProfile,
        release_id: uuid.UUID,
        quality_gate_id: uuid.UUID,
    ) -> tuple[AssetPoolEligibility, ...]:
        table = (
            _RESEARCH_ELIGIBILITY
            if profile == "research_backtest"
            else _PRODUCTION_ELIGIBILITY
        )
        rows = tuple(
            connection.execute(
                select(table, _SECURITY, _LISTING)
                .join(_SECURITY, _SECURITY.c.security_sid == table.c.security_sid)
                .join(_LISTING, _LISTING.c.listing_sid == table.c.listing_sid)
                .where(table.c.asset_pool_revision_id == release_id)
                .order_by(table.c.security_sid)
            ).mappings()
        )
        if not rows or any(row["quality_gate_id"] != quality_gate_id for row in rows):
            raise ValueError("Asset Pool eligibility does not bind its exact quality gate")
        return tuple(
            AssetPoolEligibility(
                security_sid=row["security_sid"],
                listing_sid=row["listing_sid"],
                security_key=str(row["security_key"]),
                name=str(row["name"]),
                asset_class=str(row["asset_class"]),
                instrument_type=str(row["instrument_type"]),
                venue_mic=str(row["venue_mic"]),
                currency=str(row["currency"]),
                calendar_key=str(row["calendar_key"]),
                effective_from=(
                    row["effective_from"] if profile == "research_backtest" else None
                ),
                effective_to=(
                    row["effective_to"] if profile == "research_backtest" else None
                ),
                observed_at=(
                    None if profile == "research_backtest" else row["observed_at"]
                ),
                eligible=(
                    bool(row["is_selectable"] and row["is_tradable"])
                    if profile == "research_backtest"
                    else bool(
                        row["is_current_member"]
                        and row["is_quotable"]
                        and row["is_tradable"]
                        and row["freshness_state"] != "blocked"
                    )
                ),
                reason_codes=tuple(str(item) for item in row["reason_codes"]),
                is_member=(
                    bool(row["is_member"])
                    if profile == "research_backtest"
                    else bool(row["is_current_member"])
                ),
                is_warmup_ready=(
                    bool(row["is_warmup_ready"])
                    if profile == "research_backtest"
                    else True
                ),
                is_selectable=(
                    bool(row["is_selectable"])
                    if profile == "research_backtest"
                    else bool(
                        row["is_current_member"]
                        and row["is_quotable"]
                        and row["is_tradable"]
                        and row["freshness_state"] != "blocked"
                    )
                ),
                is_tradable=bool(row["is_tradable"]),
                valuation_state=(
                    str(row["valuation_state"])
                    if profile == "research_backtest"
                    else (
                        "current_quote_available"
                        if row["is_quotable"]
                        else "current_quote_unavailable"
                    )
                ),
            )
            for row in rows
        )

    @staticmethod
    def _lifecycle_events(
        connection: Connection,
        *,
        membership_revision_id: uuid.UUID,
    ) -> tuple[AssetPoolLifecycleEvent, ...]:
        """Resolve lifecycle evidence through the membership's pinned import.

        Lifecycle rows are metadata, not an independently mutable runtime
        lookup.  Following the membership artifact dependency keeps replay on
        the exact qualified-import snapshot that produced the pool.
        """

        import_snapshot_ids = tuple(
            connection.scalars(
                select(_IMPORT.c.import_snapshot_id)
                .select_from(
                    _MEMBERSHIP_REVISION.join(
                        _DEPENDENCY,
                        _DEPENDENCY.c.artifact_id == _MEMBERSHIP_REVISION.c.artifact_id,
                    ).join(
                        _IMPORT,
                        _IMPORT.c.artifact_id == _DEPENDENCY.c.depends_on_artifact_id,
                    )
                )
                .where(
                    and_(
                        _MEMBERSHIP_REVISION.c.membership_revision_id
                        == membership_revision_id,
                        _DEPENDENCY.c.role == "qualified_import",
                    )
                )
            )
        )
        if len(import_snapshot_ids) != 1:
            raise ValueError("Asset Pool membership does not pin exactly one lifecycle source")
        rows = tuple(
            connection.execute(
                select(_LIFECYCLE)
                .where(_LIFECYCLE.c.lifecycle_revision_id == import_snapshot_ids[0])
                .order_by(_LIFECYCLE.c.security_sid, _LIFECYCLE.c.effective_session)
            ).mappings()
        )
        return tuple(
            AssetPoolLifecycleEvent(
                lifecycle_event_id=row["lifecycle_event_id"],
                lifecycle_revision_id=row["lifecycle_revision_id"],
                security_sid=row["security_sid"],
                event_type=str(row["event_type"]),
                known_at=row["known_at"],
                effective_session=row["effective_session"],
                last_trading_session=row["last_trading_session"],
                settlement_session=row["settlement_session"],
                settlement_document=(
                    None if row["settlement_document"] is None else dict(row["settlement_document"])
                ),
                evidence_fingerprint=str(row["evidence_fingerprint"]),
            )
            for row in rows
        )


def _apply_eligibility(pool: ResolvedAssetPool, frame: pd.DataFrame) -> pd.DataFrame:
    if "security_sid" not in frame.columns:
        raise ValueError("valuation Dataset lacks Security identity")
    if pool.profile == "production_current":
        eligible = {str(value) for value in pool.eligible_security_sids}
        return frame.loc[frame["security_sid"].astype(str).isin(eligible)].sort_index()
    if "session_date" in frame.columns:
        session_source = frame["session_date"]
    elif "session_date" in frame.index.names:
        session_source = frame.index.get_level_values("session_date")
    else:
        raise ValueError("research valuation Dataset lacks session_date")

    # Partition the frame once by Security, then evaluate only the rows that can
    # belong to each PIT interval.  The former implementation compared every
    # interval with the complete valuation table (O(rows * intervals)); the
    # Asset Pool already supplies exact Security intervals, so that repeated
    # full-table scan carried no additional quality or identity guarantee.
    sessions = pd.to_datetime(session_source, errors="raise").to_numpy(
        dtype="datetime64[D]"
    )
    security = frame["security_sid"].astype(str).to_numpy(copy=False)
    positions = pd.Series(
        np.arange(len(frame), dtype=np.int64),
        copy=False,
    ).groupby(security, sort=False).indices
    mask = np.zeros(len(frame), dtype=bool)
    for item in pool.eligibility:
        if not item.selection_eligible or item.effective_from is None:
            continue
        security_positions = positions.get(str(item.security_sid))
        if security_positions is None:
            continue
        interval_sessions = sessions[security_positions]
        interval = interval_sessions >= np.datetime64(item.effective_from, "D")
        if item.effective_to is not None:
            interval &= interval_sessions < np.datetime64(item.effective_to, "D")
        mask[security_positions] |= interval
    return frame.iloc[np.flatnonzero(mask)].sort_index()


def _apply_pool_population(pool: ResolvedAssetPool, frame: pd.DataFrame) -> pd.DataFrame:
    """Exclude unrelated Securities without truncating a held Security at membership exit."""

    if "security_sid" not in frame.columns:
        raise ValueError("valuation Dataset lacks Security identity")
    eligible = {str(value) for value in pool.eligible_security_sids}
    for event in pool.lifecycle_events:
        if str(event.security_sid) not in eligible:
            continue
        document = event.settlement_document
        if not isinstance(document, dict):
            continue
        legs = document.get("settlement_legs")
        if not isinstance(legs, list):
            continue
        eligible.update(
            str(leg["target_security_id"])
            for leg in legs
            if isinstance(leg, dict) and leg.get("target_security_id") is not None
        )
    return frame.loc[frame["security_sid"].astype(str).isin(eligible)].sort_index()
