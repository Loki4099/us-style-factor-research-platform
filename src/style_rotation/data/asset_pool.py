"""The single v0.24 Asset Pool interface for every downstream consumer."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from sqlalchemy import Engine, and_, select, text
from sqlalchemy.engine import Connection

from style_rotation.config.runtime_release import runtime_contract_release
from style_rotation.core.canonical import sha256_hexdigest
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
_MEMBERSHIP_INTERVAL = V024_METADATA.tables["data.universe_membership_interval"]
_BINDING = V024_METADATA.tables["data.asset_pool_data_binding"]
_REVISION = V024_METADATA.tables["data.dataset_revision"]
_ASSESSMENT = V024_METADATA.tables["data.dataset_quality_assessment"]
_RESEARCH_ASSET_STATE = V024_METADATA.tables["data.research_asset_state_interval"]
_PRODUCTION_ELIGIBILITY = V024_METADATA.tables["data.production_eligibility_snapshot"]
_SECURITY = V024_METADATA.tables["catalog.security"]
_LISTING = V024_METADATA.tables["catalog.listing"]
_IDENTIFIER = V024_METADATA.tables["catalog.identifier_interval"]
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
    knowledge_cutoff_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AssetPoolAssetState:
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    security_key: str
    name: str
    market_key: str
    instrument_family: str
    venue_mic: str
    currency: str
    calendar_key: str
    effective_from: date | None
    effective_to: date | None
    observed_at: datetime | None
    data_admitted: bool
    reason_codes: tuple[str, ...]
    is_member: bool = True
    has_usable_market_data: bool = True
    is_tradable: bool = True
    valuation_state: str = "system_total_return_close_available"

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,31}", self.market_key):
            raise ValueError("Asset Pool market_key is not canonical")
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", self.instrument_family):
            raise ValueError("Asset Pool instrument_family is not canonical")
        if not re.fullmatch(r"[A-Z]{3}", self.currency):
            raise ValueError("Asset Pool currency is not canonical")

    @property
    def population_available(self) -> bool:
        """Whether objective Asset-layer facts admit this population interval."""

        return self.data_admitted and self.is_member and self.has_usable_market_data


@dataclass(frozen=True, slots=True)
class AssetPoolMembershipInterval:
    security_sid: uuid.UUID
    effective_from: date
    effective_to: date | None


@dataclass(frozen=True, slots=True)
class AssetRuntimeScope:
    """Minimal operational coordinate shared by every downstream layer.

    Economic descriptions such as sector, theme or bond maturity deliberately
    do not appear here.  Those facts may be documented independently, but they
    cannot change whether an otherwise valid daily panel is executable.
    """

    universe_key: str
    market_keys: tuple[str, ...]
    instrument_families: tuple[str, ...]
    currencies: tuple[str, ...]
    calendar_keys: tuple[str, ...]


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
    asset_states: tuple[AssetPoolAssetState, ...]
    membership_intervals: tuple[AssetPoolMembershipInterval, ...] = ()
    lifecycle_events: tuple[AssetPoolLifecycleEvent, ...] = ()
    display_name: str | None = None

    @property
    def available_security_sids(self) -> frozenset[uuid.UUID]:
        return frozenset(
            item.security_sid for item in self.asset_states if item.population_available
        )

    @property
    def blocked_security_sids(self) -> frozenset[uuid.UUID]:
        return frozenset(
            item.security_sid for item in self.asset_states if not item.population_available
        )

    def binding(self, role: str) -> AssetPoolDatasetBinding:
        matches = tuple(item for item in self.bindings if item.dataset_role == role)
        if len(matches) != 1:
            raise LookupError(f"Asset Pool does not bind exactly one Dataset role: {role}")
        return matches[0]

    def runtime_scope(
        self,
        *,
        visible_security_sids: frozenset[uuid.UUID] | None = None,
    ) -> AssetRuntimeScope:
        visible = (
            self.available_security_sids if visible_security_sids is None else visible_security_sids
        )
        states = tuple(
            item
            for item in self.asset_states
            if item.population_available and item.security_sid in visible
        )
        if not states:
            raise ValueError("asset_runtime_scope_has_no_available_securities")
        markets = tuple(sorted({item.market_key for item in states}))
        families = tuple(sorted({item.instrument_family for item in states}))
        currencies = tuple(sorted({item.currency for item in states}))
        calendars = tuple(sorted({item.calendar_key for item in states}))
        if not currencies or not calendars:
            raise ValueError("asset_runtime_scope_is_incomplete")
        return AssetRuntimeScope(
            universe_key=self.universe_key,
            market_keys=markets,
            instrument_families=families,
            currencies=currencies,
            calendar_keys=calendars,
        )


@dataclass(frozen=True, slots=True)
class AssetPoolValuationViews:
    """Two projections of one quality-passed valuation Dataset revision.

    ``population`` contains rows inside the objective Asset-state intervals.
    It expresses membership and usable data, not an experiment's asset choice
    or configuration-specific readiness.
    ``execution`` contains rows for every Security that is eligible at any
    point in the pinned pool, so an already-held Security can still be valued
    and sold after it leaves the selectable universe. The Model target builder
    may also read this projection for outcome prices only; it never turns those
    post-membership rows into features or selectable observations.
    """

    population: pd.DataFrame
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
    available_security_count: int
    release_fingerprint: str
    generation: int
    market_keys: tuple[str, ...]
    instrument_families: tuple[str, ...]
    currencies: tuple[str, ...]
    calendar_keys: tuple[str, ...]
    display_name: str | None = None


@dataclass(frozen=True, slots=True)
class AssetPoolSelectableAsset:
    """One Security that can be included in a browser-session experiment."""

    security_sid: uuid.UUID
    security_key: str
    symbol: str
    name: str
    market_key: str
    instrument_family: str
    venue_mic: str
    currency: str
    calendar_key: str
    available_from: date | None
    available_to: date | None
    interval_count: int
    currently_available: bool


@dataclass(frozen=True, slots=True)
class AssetPoolSelectableCatalog:
    asset_pool_revision_id: uuid.UUID
    activation_channel: str
    release_fingerprint: str
    items: tuple[AssetPoolSelectableAsset, ...]


def _display_symbol(security_key: str, *, market_key: str) -> str:
    """Project a stable internal Security key into a user-facing local symbol."""

    value = security_key.removeprefix("v024:")
    if market_key == "CN" and value.startswith("cn:"):
        return value.rsplit(":", 1)[-1].upper()
    return value.upper()


class AssetPoolService:
    """Resolve, pin and read one exact gated Asset Pool release.

    Research and production share this interface, but never share admission
    state: the profile, gate and every bound Dataset assessment must agree.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._dataset_reader = DatasetRevisionReader(
            engine,
            data_contract_sha256=runtime_contract_release().component_sha256("data_contracts"),
        )

    def list_active_routes(self, *, profile: AssetPoolProfile):
        """Routing metadata only; consumers still resolve their exact gated pool."""
        from types import SimpleNamespace
        query = (
            select(_HEAD.c.activation_channel, _UNIVERSE.c.universe_key)
            .select_from(_HEAD.join(_RELEASE, _HEAD.c.asset_pool_revision_id == _RELEASE.c.asset_pool_revision_id)
                .join(_UNIVERSE, _RELEASE.c.universe_definition_id == _UNIVERSE.c.universe_definition_id)
                .join(_GATE, _RELEASE.c.quality_gate_id == _GATE.c.quality_gate_id))
            .where(_HEAD.c.usage_profile == profile,
                   _RELEASE.c.usage_profile == profile,
                   _GATE.c.usage_profile == profile,
                   _GATE.c.asset_pool_revision_id == _RELEASE.c.asset_pool_revision_id,
                   _GATE.c.admission_status == "passed", _GATE.c.blocker_count == 0)
            .order_by(_HEAD.c.activation_channel)
        )
        with self._engine.connect() as connection:
            return tuple(SimpleNamespace(**dict(row)) for row in connection.execute(query).mappings())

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
            runtime_scope = resolved.runtime_scope()
            active.append(
                ActiveAssetPool(
                    asset_pool_revision_id=resolved.asset_pool_revision_id,
                    profile=resolved.profile,
                    activation_channel=resolved.activation_channel,
                    universe_key=resolved.universe_key,
                    membership_mode=resolved.membership_mode,
                    coverage_start=resolved.coverage_start,
                    coverage_end=resolved.coverage_end,
                    available_security_count=len(resolved.available_security_sids),
                    release_fingerprint=resolved.release_fingerprint,
                    generation=resolved.head_generation,
                    market_keys=runtime_scope.market_keys,
                    instrument_families=runtime_scope.instrument_families,
                    currencies=runtime_scope.currencies,
                    calendar_keys=runtime_scope.calendar_keys,
                    display_name=resolved.display_name,
                )
            )
        return tuple(active)

    def list_selectable_assets(
        self,
        *,
        profile: AssetPoolProfile,
        activation_channel: str,
    ) -> AssetPoolSelectableCatalog:
        """Publish the exact quality-admitted Security catalog for one active pool.

        Historical intervals are collapsed only for display.  The experiment
        compiler and run context continue to use every time-local interval.
        """

        pool = self.resolve(profile=profile, activation_channel=activation_channel)
        grouped: dict[uuid.UUID, list[AssetPoolAssetState]] = {}
        for state in pool.asset_states:
            if state.population_available:
                grouped.setdefault(state.security_sid, []).append(state)
        items: list[AssetPoolSelectableAsset] = []
        for security_sid, states in grouped.items():
            states.sort(
                key=lambda item: (
                    item.effective_from or date.min,
                    item.effective_to or date.max,
                    str(item.listing_sid),
                )
            )
            representative = states[-1]
            stable_identity = {
                (
                    item.security_key,
                    item.market_key,
                    item.instrument_family,
                    item.currency,
                    item.calendar_key,
                )
                for item in states
            }
            if len(stable_identity) != 1:
                raise ValueError("Asset Pool selectable Security identity is inconsistent")
            starts = [item.effective_from for item in states if item.effective_from is not None]
            finite_ends = [item.effective_to for item in states if item.effective_to is not None]
            currently_available = any(
                item.effective_from is None or item.effective_from <= pool.coverage_end
                for item in states
                if item.effective_to is None or pool.coverage_end < item.effective_to
            )
            symbol = _display_symbol(
                representative.security_key,
                market_key=representative.market_key,
            )
            items.append(
                AssetPoolSelectableAsset(
                    security_sid=security_sid,
                    security_key=representative.security_key,
                    symbol=symbol,
                    name=representative.name,
                    market_key=representative.market_key,
                    instrument_family=representative.instrument_family,
                    venue_mic=representative.venue_mic,
                    currency=representative.currency,
                    calendar_key=representative.calendar_key,
                    available_from=min(starts) if starts else None,
                    available_to=None if len(finite_ends) < len(states) else max(finite_ends),
                    interval_count=len(states),
                    currently_available=currently_available,
                )
            )
        items.sort(key=lambda item: (item.symbol.casefold(), str(item.security_sid)))
        if not items:
            raise ValueError("Asset Pool has no selectable Securities")
        return AssetPoolSelectableCatalog(
            asset_pool_revision_id=pool.asset_pool_revision_id,
            activation_channel=pool.activation_channel,
            release_fingerprint=pool.release_fingerprint,
            items=tuple(items),
        )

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
                            _RELEASE.c.asset_pool_revision_id == _HEAD.c.asset_pool_revision_id,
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
                                _RELEASE.c.asset_pool_revision_id == asset_pool_revision_id,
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
                raise LookupError(f"no {profile} Asset Pool release for {activation_channel}")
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
            disclosure = gate["disclosure_document"]
            display_name_value = (
                disclosure.get("pool_display_name") if isinstance(disclosure, dict) else None
            )
            display_name = (
                display_name_value.strip()
                if isinstance(display_name_value, str) and display_name_value.strip()
                else None
            )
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
                            _UNIVERSE.c.universe_definition_id == release["universe_definition_id"],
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
                        _REVISION.c.knowledge_cutoff_at,
                        _ASSESSMENT.c.usage_profile.label("assessment_profile"),
                        _ASSESSMENT.c.admission_status,
                        _ASSESSMENT.c.blocker_count,
                    )
                    .select_from(
                        _BINDING.join(
                            _REVISION,
                            _REVISION.c.dataset_revision_id == _BINDING.c.dataset_revision_id,
                        ).join(
                            _ASSESSMENT,
                            _ASSESSMENT.c.quality_assessment_id == _BINDING.c.quality_assessment_id,
                        )
                    )
                    .where(_BINDING.c.data_binding_set_id == release["data_binding_set_id"])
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
            asset_states = self._asset_states(
                connection,
                profile=profile,
                release_id=release_id,
                quality_gate_id=release["quality_gate_id"],
            )
            membership_intervals = tuple(
                AssetPoolMembershipInterval(
                    security_sid=row["security_sid"],
                    effective_from=row["effective_from"],
                    effective_to=row["effective_to"],
                )
                for row in connection.execute(
                    select(
                        _MEMBERSHIP_INTERVAL.c.security_sid,
                        _MEMBERSHIP_INTERVAL.c.effective_from,
                        _MEMBERSHIP_INTERVAL.c.effective_to,
                    )
                    .where(
                        _MEMBERSHIP_INTERVAL.c.membership_revision_id
                        == release["membership_revision_id"]
                    )
                    .order_by(
                        _MEMBERSHIP_INTERVAL.c.security_sid,
                        _MEMBERSHIP_INTERVAL.c.effective_from,
                    )
                ).mappings()
            )
            if not membership_intervals:
                raise ValueError("Asset Pool membership revision has no intervals")
            lifecycle_events = (
                self._lifecycle_events(
                    connection,
                    membership_revision_id=release["membership_revision_id"],
                )
                if profile == "research_backtest"
                else ()
            )
            if connection.engine.url.database == "style_rotation_v030_candidate":
                from style_rotation.data.reviewed_lifecycle import current_events, combine_events
                lifecycle_events = combine_events(lifecycle_events, current_events(connection))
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
                    knowledge_cutoff_at=row["knowledge_cutoff_at"],
                )
                for row in bindings
            ),
            asset_states=asset_states,
            membership_intervals=membership_intervals,
            lifecycle_events=lifecycle_events,
            display_name=display_name,
        )

    def verify_dependencies(
        self,
        pool: ResolvedAssetPool,
        *,
        data_root: Path,
        excluded_roles: frozenset[str] = frozenset(),
    ) -> None:
        for binding in pool.bindings:
            if binding.dataset_role in excluded_roles:
                continue
            self._dataset_reader.verify_location(
                dataset_revision_id=binding.dataset_revision_id,
                revision_fingerprint=binding.revision_fingerprint,
                data_root=data_root,
            )

    def load_dataset(
        self,
        pool: ResolvedAssetPool,
        *,
        role: str,
        data_root: Path,
        enforce_asset_state: bool = True,
        start: date | None = None,
        end: date | None = None,
        columns: tuple[str, ...] | None = None,
        reference_security_key: str | None = None,
        dataset_subject_key: str | None = None,
    ) -> pd.DataFrame:
        """Read one bounded slice of an exact revision through the Asset Pool."""

        if reference_security_key is not None and dataset_subject_key is not None:
            raise ValueError("Asset Pool Dataset read has conflicting subject selectors")
        binding = pool.binding(role)
        requested_start = start or binding.coverage_start
        requested_end = end or binding.coverage_end
        if requested_start < binding.coverage_start or requested_end > binding.coverage_end:
            raise ValueError("Asset Pool Dataset read escapes the bound revision coverage")
        bounded_request = start is not None or end is not None or columns is not None
        subject_keys: tuple[str, ...] = ()
        if bounded_request and role == "valuation_market":
            subject_keys = tuple(sorted({str(item.listing_sid) for item in pool.asset_states}))
        elif bounded_request and role == "calendar":
            subject_keys = tuple(sorted({item.calendar_key for item in pool.asset_states}))
        reference_security_sid: uuid.UUID | None = None
        if reference_security_key is not None:
            with self._engine.connect() as connection:
                security_sids = tuple(
                    connection.scalars(
                        select(_SECURITY.c.security_sid).where(
                            _SECURITY.c.security_key == reference_security_key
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
                raise ValueError(
                    "Asset Pool reference Security cannot resolve exactly once: "
                    f"{role}:{reference_security_key}"
                )
            reference_security_sid = security_sids[0]
            subject_keys = (str(listing_sids[0]),)
        elif dataset_subject_key is not None:
            subject_keys = (dataset_subject_key,)
        projected_columns = columns
        if columns is not None and (
            enforce_asset_state or reference_security_key is not None or role == "valuation_market"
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
        if reference_security_key is not None:
            if reference_security_sid is None or "security_sid" not in frame.columns:
                raise ValueError(f"Asset Pool reference Security has no identity column: {role}")
            frame = frame.loc[
                frame["security_sid"].astype(str).eq(str(reference_security_sid))
            ].copy()
            if frame.empty:
                raise ValueError(f"Asset Pool reference Security has no rows: {role}")
        elif dataset_subject_key is not None and frame.empty:
            raise ValueError(f"Asset Pool Dataset subject has no rows: {role}")
        if not enforce_asset_state or role != "valuation_market":
            return frame
        return _apply_asset_state(pool, frame)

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
            enforce_asset_state=False,
            start=start,
            end=end,
            columns=columns,
        )
        return project_valuation_views(pool, frame)

    @staticmethod
    def _asset_states(
        connection: Connection,
        *,
        profile: AssetPoolProfile,
        release_id: uuid.UUID,
        quality_gate_id: uuid.UUID,
    ) -> tuple[AssetPoolAssetState, ...]:
        table = _RESEARCH_ASSET_STATE if profile == "research_backtest" else _PRODUCTION_ELIGIBILITY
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
            raise ValueError("Asset Pool state does not bind its exact quality gate")
        return tuple(
            AssetPoolAssetState(
                security_sid=row["security_sid"],
                listing_sid=row["listing_sid"],
                security_key=str(row["security_key"]),
                name=str(row["name"]),
                market_key=str(row["market_key"]),
                instrument_family=str(row["instrument_family"]),
                venue_mic=str(row["venue_mic"]),
                currency=str(row["currency"]),
                calendar_key=str(row["calendar_key"]),
                effective_from=(row["effective_from"] if profile == "research_backtest" else None),
                effective_to=(row["effective_to"] if profile == "research_backtest" else None),
                observed_at=(None if profile == "research_backtest" else row["observed_at"]),
                data_admitted=(
                    bool(row["has_usable_market_data"])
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
                has_usable_market_data=(
                    bool(row["has_usable_market_data"])
                    if profile == "research_backtest"
                    else bool(row["is_quotable"] and row["freshness_state"] != "blocked")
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
                        _MEMBERSHIP_REVISION.c.membership_revision_id == membership_revision_id,
                        _DEPENDENCY.c.role == "qualified_import",
                    )
                )
            )
        )
        if (
            not import_snapshot_ids
            and connection.engine.url.database == "style_rotation_v030_candidate"
        ):
            # Reviewed member changes inherit the exact lifecycle source of
            # their pinned member ancestor. Never use a latest/global import.
            import_snapshot_ids = tuple(
                connection.scalars(
                    text("""
                WITH RECURSIVE ancestors(artifact_id,universe_definition_id) AS (
                    SELECT artifact_id,universe_definition_id FROM data.membership_revision
                    WHERE membership_revision_id=:id
                    UNION
                    SELECT parent.artifact_id,parent.universe_definition_id
                    FROM ancestors child
                    JOIN lineage.artifact_dependency d ON d.artifact_id=child.artifact_id
                    JOIN data.membership_revision parent
                      ON parent.artifact_id=d.depends_on_artifact_id
                    WHERE d.role IN ('reviewed_membership_evidence','dated_membership_evidence')
                      AND parent.universe_definition_id=child.universe_definition_id
                )
                SELECT DISTINCT q.import_snapshot_id FROM ancestors a
                JOIN lineage.artifact_dependency d ON d.artifact_id=a.artifact_id
                JOIN data.qualified_import_snapshot q ON q.artifact_id=d.depends_on_artifact_id
                WHERE d.role='qualified_import'
            """),
                    dict(id=membership_revision_id),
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
        legacy_targets = tuple(
            sorted(
                {
                    target
                    for row in rows
                    for target in _lifecycle_successor_targets(row["settlement_document"])
                }
            )
        )
        alias_rows = (
            ()
            if not legacy_targets
            else tuple(
                connection.execute(
                    select(
                        _IDENTIFIER.c.identifier_value,
                        _IDENTIFIER.c.security_sid,
                        _IDENTIFIER.c.evidence_fingerprint,
                    ).where(
                        _IDENTIFIER.c.provider_key == "migratorybird_v022_lifecycle_evidence",
                        _IDENTIFIER.c.identifier_type == "legacy_security_sid",
                        _IDENTIFIER.c.identifier_value.in_(legacy_targets),
                    )
                ).mappings()
            )
        )
        if len({str(row["identifier_value"]) for row in alias_rows}) != len(alias_rows):
            raise ValueError("Lifecycle successor alias is not unique")
        aliases = {
            str(row["identifier_value"]): (
                row["security_sid"],
                str(row["evidence_fingerprint"]),
            )
            for row in alias_rows
        }
        result: list[AssetPoolLifecycleEvent] = []
        for row in rows:
            document, evidence_fingerprint = _canonical_lifecycle_settlement(
                row["settlement_document"],
                evidence_fingerprint=str(row["evidence_fingerprint"]),
                aliases=aliases,
            )
            result.append(
                AssetPoolLifecycleEvent(
                    lifecycle_event_id=row["lifecycle_event_id"],
                    lifecycle_revision_id=row["lifecycle_revision_id"],
                    security_sid=row["security_sid"],
                    event_type=str(row["event_type"]),
                    known_at=row["known_at"],
                    effective_session=row["effective_session"],
                    last_trading_session=row["last_trading_session"],
                    settlement_session=row["settlement_session"],
                    settlement_document=document,
                    evidence_fingerprint=evidence_fingerprint,
                )
            )
        return tuple(result)


def _lifecycle_successor_targets(document: object) -> tuple[str, ...]:
    if not isinstance(document, dict):
        return ()
    legs = document.get("settlement_legs")
    if not isinstance(legs, list):
        return ()
    return tuple(
        str(leg["target_security_id"])
        for leg in legs
        if isinstance(leg, dict) and leg.get("target_security_id") is not None
    )


def _canonical_lifecycle_settlement(
    document: object,
    *,
    evidence_fingerprint: str,
    aliases: dict[str, tuple[uuid.UUID, str]],
) -> tuple[dict[str, object] | None, str]:
    if not isinstance(document, dict):
        return None, evidence_fingerprint
    result = dict(document)
    source_legs = result.get("settlement_legs")
    if not isinstance(source_legs, list):
        return result, evidence_fingerprint
    legs: list[object] = []
    resolutions: list[dict[str, str]] = []
    for source_leg in source_legs:
        if not isinstance(source_leg, dict):
            legs.append(source_leg)
            continue
        leg = dict(source_leg)
        source_target = leg.get("target_security_id")
        alias = None if source_target is None else aliases.get(str(source_target))
        if alias is not None:
            canonical_security_sid, alias_evidence = alias
            leg["target_security_id"] = str(canonical_security_sid)
            resolutions.append(
                {
                    "source_target_security_id": str(source_target),
                    "canonical_target_security_id": str(canonical_security_sid),
                    "alias_evidence_fingerprint": alias_evidence,
                }
            )
        legs.append(leg)
    result["settlement_legs"] = legs
    if not resolutions:
        return result, evidence_fingerprint
    ordered = tuple(sorted(resolutions, key=lambda item: item["source_target_security_id"]))
    result["v024_successor_identity_resolution"] = list(ordered)
    return (
        result,
        sha256_hexdigest(
            {
                "lifecycle_evidence_fingerprint": evidence_fingerprint,
                "successor_identity_resolution": ordered,
            }
        ),
    )


def _apply_asset_state(pool: ResolvedAssetPool, frame: pd.DataFrame) -> pd.DataFrame:
    if "security_sid" not in frame.columns:
        raise ValueError("valuation Dataset lacks Security identity")
    if pool.profile == "production_current":
        available = {str(value) for value in pool.available_security_sids}
        return frame.loc[frame["security_sid"].astype(str).isin(available)].sort_index()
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
    sessions = pd.to_datetime(session_source, errors="raise").to_numpy(dtype="datetime64[D]")
    security = frame["security_sid"].astype(str).to_numpy(copy=False)
    positions = (
        pd.Series(
            np.arange(len(frame), dtype=np.int64),
            copy=False,
        )
        .groupby(security, sort=False)
        .indices
    )
    mask = np.zeros(len(frame), dtype=bool)
    for item in pool.asset_states:
        if not item.population_available or item.effective_from is None:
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
    available = {str(value) for value in pool.available_security_sids}
    for event in pool.lifecycle_events:
        if str(event.security_sid) not in available:
            continue
        document = event.settlement_document
        if not isinstance(document, dict):
            continue
        legs = document.get("settlement_legs")
        if not isinstance(legs, list):
            continue
        available.update(
            str(leg["target_security_id"])
            for leg in legs
            if isinstance(leg, dict) and leg.get("target_security_id") is not None
        )
    return frame.loc[frame["security_sid"].astype(str).isin(available)].sort_index()


def project_valuation_views(
    pool: ResolvedAssetPool, frame: pd.DataFrame
) -> AssetPoolValuationViews:
    """Apply the same pinned population/holding rules to either admitted reader."""
    execution = _apply_pool_population(pool, frame)
    return AssetPoolValuationViews(
        population=_apply_asset_state(pool, execution), execution=execution
    )
