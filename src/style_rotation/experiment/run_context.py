"""The single v0.24 research/production run-input boundary.

This module deliberately owns no SQL and knows no physical Asset Pool tables.
It binds one already-gated :class:`ResolvedAssetPool` into a deterministic,
frequency-independent run context and reloads every frame through the same
``AssetPoolService`` boundary.
"""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from time import perf_counter
from typing import Literal, Protocol

import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.config.current_release import (
    current_release_manifest,
    validate_current_release_repository,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolProfile,
    AssetPoolService,
    AssetPoolValuationViews,
    ResolvedAssetPool,
)
from style_rotation.experiment.market_environment import (
    MarketExecutionEnvironmentError,
    require_market_execution_environment,
    resolve_market_execution_environment,
)
from style_rotation.factor.library_catalog import load_factor_registry

_REQUIRED_DATASET_ROLES = (
    "benchmark_market",
    "calendar",
    "valuation_market",
)
_HASH_LENGTH = 64


class RunContextError(ValueError):
    """A v0.24 run cannot be bound to one exact, quality-passed input context."""


class _AssetPoolBoundary(Protocol):
    def resolve(
        self,
        *,
        profile: AssetPoolProfile,
        activation_channel: str,
        asset_pool_revision_id: uuid.UUID | None = None,
    ) -> ResolvedAssetPool: ...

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
    ) -> pd.DataFrame: ...

    def load_valuation_views(
        self,
        pool: ResolvedAssetPool,
        *,
        data_root: Path,
        start: date | None = None,
        end: date | None = None,
        columns: tuple[str, ...] | None = None,
    ) -> AssetPoolValuationViews: ...


@dataclass(frozen=True, slots=True)
class ResolvedRunWindow:
    """The complete backend-resolved window required by the v0.24 contract."""

    requested_start: date
    requested_end: date
    input_history_start: date
    first_factor_ready_session: date
    first_model_prediction_session: date
    first_decision_session: date
    first_execution_session: date
    last_valid_decision_session: date
    last_valid_execution_session: date
    result_end_session: date

    def __post_init__(self) -> None:
        if self.requested_start > self.requested_end:
            raise RunContextError("run_context_window_reversed")
        if self.input_history_start > self.requested_start:
            raise RunContextError("run_context_warmup_starts_after_requested_window")
        if not (
            self.input_history_start
            <= self.first_factor_ready_session
            <= self.first_model_prediction_session
            <= self.first_decision_session
        ):
            raise RunContextError("run_context_first_ready_sessions_are_not_ordered")
        if self.requested_start > self.first_decision_session:
            raise RunContextError("run_context_first_decision_precedes_requested_window")
        if self.first_decision_session > self.last_valid_decision_session:
            raise RunContextError("run_context_has_no_valid_decision_interval")
        if self.first_execution_session > self.last_valid_execution_session:
            raise RunContextError("run_context_has_no_valid_execution_interval")
        if (
            self.first_execution_session <= self.first_decision_session
            or self.last_valid_execution_session <= self.last_valid_decision_session
        ):
            raise RunContextError("run_context_execution_does_not_follow_decision")
        if not (
            self.first_execution_session
            <= self.last_valid_execution_session
            <= self.result_end_session
            <= self.requested_end
        ):
            raise RunContextError("run_context_execution_or_result_exceeds_requested_window")

    def identity_document(self) -> dict[str, date]:
        return {
            "requested_start": self.requested_start,
            "requested_end": self.requested_end,
            "input_history_start": self.input_history_start,
            "first_factor_ready_session": self.first_factor_ready_session,
            "first_model_prediction_session": self.first_model_prediction_session,
            "first_decision_session": self.first_decision_session,
            "first_execution_session": self.first_execution_session,
            "last_valid_decision_session": self.last_valid_decision_session,
            "last_valid_execution_session": self.last_valid_execution_session,
            "result_end_session": self.result_end_session,
        }


@dataclass(frozen=True, slots=True)
class RunDatasetBinding:
    dataset_role: str
    data_category: str
    dataset_key: str
    dataset_revision_id: uuid.UUID
    revision_fingerprint: str
    quality_assessment_id: uuid.UUID

    def identity_document(self) -> dict[str, object]:
        return {
            "dataset_role": self.dataset_role,
            "data_category": self.data_category,
            "dataset_key": self.dataset_key,
            "dataset_revision_id": self.dataset_revision_id,
            "revision_fingerprint": self.revision_fingerprint,
            "quality_assessment_id": self.quality_assessment_id,
        }


@dataclass(frozen=True, slots=True)
class RunSecurityAssetState:
    """Exact objective membership, market-data, trading, and valuation state."""

    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    security_key: str
    market_key: str
    instrument_family: str
    currency: str
    calendar_key: str
    effective_from: date | None
    effective_to: date | None
    is_member: bool = True
    has_usable_market_data: bool = True
    is_tradable: bool = True
    valuation_state: str = "system_total_return_close_available"
    reason_codes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.security_key.strip():
            raise RunContextError("run_context_security_key_is_blank")
        if (
            self.effective_from is not None
            and self.effective_to is not None
            and self.effective_from >= self.effective_to
        ):
            raise RunContextError("run_context_security_asset_state_is_reversed")

    def identity_document(self) -> dict[str, object]:
        return {
            "security_sid": self.security_sid,
            "listing_sid": self.listing_sid,
            "security_key": self.security_key,
            "market_key": self.market_key,
            "instrument_family": self.instrument_family,
            "currency": self.currency,
            "calendar_key": self.calendar_key,
            "effective_from": self.effective_from,
            "effective_to": self.effective_to,
            "is_member": self.is_member,
            "has_usable_market_data": self.has_usable_market_data,
            "is_tradable": self.is_tradable,
            "valuation_state": self.valuation_state,
            "reason_codes": self.reason_codes,
        }

    @property
    def population_available(self) -> bool:
        return self.is_member and self.has_usable_market_data


@dataclass(frozen=True, slots=True)
class RunLifecycleEvent:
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

    def __post_init__(self) -> None:
        if self.known_at.tzinfo is None or self.known_at.utcoffset() is None:
            raise RunContextError("run_context_lifecycle_known_at_is_naive")
        if len(self.evidence_fingerprint) != _HASH_LENGTH:
            raise RunContextError("run_context_lifecycle_evidence_hash_is_invalid")
        if (
            self.last_trading_session is not None
            and self.settlement_session is not None
            and self.settlement_session < self.last_trading_session
        ):
            raise RunContextError("run_context_lifecycle_settlement_precedes_last_trade")

    def identity_document(self) -> dict[str, object]:
        return {
            "lifecycle_event_id": self.lifecycle_event_id,
            "lifecycle_revision_id": self.lifecycle_revision_id,
            "security_sid": self.security_sid,
            "event_type": self.event_type,
            "known_at": self.known_at,
            "effective_session": self.effective_session,
            "last_trading_session": self.last_trading_session,
            "settlement_session": self.settlement_session,
            "settlement_document": self.settlement_document,
            "evidence_fingerprint": self.evidence_fingerprint,
        }


@dataclass(frozen=True, slots=True)
class RunContextRequest:
    """Schedule-independent inputs required to resolve one run context."""

    profile: AssetPoolProfile
    activation_channel: str
    window: ResolvedRunWindow
    factor_dataset_ids: tuple[uuid.UUID, ...]
    asset_pool_revision_id: uuid.UUID | None = None
    asset_selection_mode: Literal["all_pool", "subset"] = "all_pool"
    selected_security_sids: tuple[uuid.UUID, ...] = ()
    history_dataset_roles: tuple[str, ...] = ("calendar", "valuation_market")
    result_dataset_roles: tuple[str, ...] = _REQUIRED_DATASET_ROLES


@dataclass(frozen=True, slots=True)
class ResolvedRunContext:
    """One immutable v0.24 input identity shared by all decision schedules."""

    run_context_id: str
    release_key: str
    contract_version: str
    contract_release_sha256: str
    factor_contract_sha256: str
    research_method_contract_sha256: str
    profile: AssetPoolProfile
    activation_channel: str
    market_execution_environment_key: str
    asset_selection_mode: Literal["all_pool", "subset"]
    market_keys: tuple[str, ...]
    instrument_families: tuple[str, ...]
    currencies: tuple[str, ...]
    universe_key: str
    universe_definition_id: uuid.UUID
    asset_pool_revision_id: uuid.UUID
    asset_pool_release_fingerprint: str
    quality_gate_id: uuid.UUID
    membership_revision_id: uuid.UUID
    data_binding_set_id: uuid.UUID
    knowledge_cutoff_at: datetime
    head_generation_at_resolution: int | None
    calendar_revision_id: uuid.UUID
    factor_dataset_ids: tuple[uuid.UUID, ...]
    available_security_sids: tuple[uuid.UUID, ...]
    security_asset_states: tuple[RunSecurityAssetState, ...]
    calendar_keys: tuple[str, ...]
    dataset_bindings: tuple[RunDatasetBinding, ...]
    history_dataset_roles: tuple[str, ...]
    result_dataset_roles: tuple[str, ...]
    window: ResolvedRunWindow
    lifecycle_events: tuple[RunLifecycleEvent, ...] = ()

    def __post_init__(self) -> None:
        if len(self.run_context_id) != _HASH_LENGTH:
            raise RunContextError("run_context_id_is_not_sha256")
        hashes = (
            self.contract_release_sha256,
            self.factor_contract_sha256,
            self.research_method_contract_sha256,
            self.asset_pool_release_fingerprint,
            *(item.revision_fingerprint for item in self.dataset_bindings),
        )
        if any(len(value) != _HASH_LENGTH for value in hashes):
            raise RunContextError("run_context_contains_invalid_sha256_identity")
        if self.factor_dataset_ids != tuple(sorted(set(self.factor_dataset_ids), key=str)):
            raise RunContextError("run_context_factor_dataset_ids_are_not_canonical")
        if not self.available_security_sids:
            raise RunContextError("run_context_asset_pool_has_no_available_securities")
        if self.available_security_sids != tuple(
            sorted(set(self.available_security_sids), key=str)
        ):
            raise RunContextError("run_context_security_ids_are_not_canonical")
        canonical_asset_states = tuple(
            sorted(
                set(self.security_asset_states),
                key=lambda item: (
                    str(item.security_sid),
                    str(item.listing_sid),
                    item.effective_from or date.min,
                    item.effective_to or date.max,
                    item.calendar_key,
                    item.market_key,
                    item.instrument_family,
                    item.currency,
                ),
            )
        )
        if not canonical_asset_states or self.security_asset_states != canonical_asset_states:
            raise RunContextError("run_context_security_asset_states_are_not_canonical")
        if {item.security_sid for item in self.security_asset_states} != set(
            self.available_security_sids
        ):
            raise RunContextError("run_context_security_asset_states_differ_from_security_ids")
        if tuple(sorted({item.market_key for item in self.security_asset_states})) != (
            self.market_keys
        ):
            raise RunContextError("run_context_market_scope_is_inconsistent")
        if tuple(
            sorted({item.instrument_family for item in self.security_asset_states})
        ) != self.instrument_families:
            raise RunContextError("run_context_instrument_family_is_inconsistent")
        if self.currencies != tuple(sorted(set(self.currencies))) or not self.currencies:
            raise RunContextError("run_context_currencies_are_not_canonical")
        if not {item.currency for item in self.security_asset_states}.issubset(self.currencies):
            raise RunContextError("run_context_security_currency_is_not_bound")
        if not self.calendar_keys or self.calendar_keys != tuple(sorted(set(self.calendar_keys))):
            raise RunContextError("run_context_calendar_keys_are_not_canonical")
        lifecycle_keys = tuple(
            (
                str(item.security_sid),
                item.effective_session,
                str(item.lifecycle_event_id),
            )
            for item in self.lifecycle_events
        )
        if lifecycle_keys != tuple(sorted(set(lifecycle_keys))):
            raise RunContextError("run_context_lifecycle_events_are_not_canonical")
        if not {item.calendar_key for item in self.security_asset_states}.issubset(
            self.calendar_keys
        ):
            raise RunContextError("run_context_security_asset_state_calendar_is_not_bound")
        roles = tuple(item.dataset_role for item in self.dataset_bindings)
        if roles != tuple(sorted(set(roles))):
            raise RunContextError("run_context_dataset_roles_are_not_canonical")
        if self.history_dataset_roles != tuple(sorted(set(self.history_dataset_roles))):
            raise RunContextError("run_context_history_dataset_roles_are_not_canonical")
        if self.result_dataset_roles != tuple(sorted(set(self.result_dataset_roles))):
            raise RunContextError("run_context_result_dataset_roles_are_not_canonical")
        if not {"calendar", "valuation_market"}.issubset(self.history_dataset_roles):
            raise RunContextError("run_context_history_dataset_roles_are_incomplete")
        if not set(_REQUIRED_DATASET_ROLES).issubset(self.result_dataset_roles):
            raise RunContextError("run_context_result_dataset_roles_are_incomplete")
        if set(roles) != set(self.history_dataset_roles) | set(self.result_dataset_roles):
            raise RunContextError("run_context_required_asset_pool_binding_is_missing")
        if self.run_context_id != sha256_hexdigest(self.identity_document()):
            raise RunContextError("run_context_identity_differs_from_semantic_document")

    def binding(self, role: str) -> RunDatasetBinding:
        matches = tuple(item for item in self.dataset_bindings if item.dataset_role == role)
        if len(matches) != 1:
            raise RunContextError(f"run_context_dataset_role_not_bound:{role}")
        return matches[0]

    def bind_factor_dataset_ids(
        self, dataset_revision_ids: tuple[uuid.UUID, ...]
    ) -> ResolvedRunContext:
        """Return the downstream context after Factor publication.

        Input resolution necessarily precedes Factor materialization.  An empty
        tuple therefore identifies the pre-Factor context; model and later
        stages receive the copy returned here with exact published revisions.
        """

        canonical = tuple(sorted(set(dataset_revision_ids), key=str))
        if not canonical or len(canonical) != len(dataset_revision_ids):
            raise RunContextError("run_context_factor_dataset_revision_is_invalid")
        values = {
            **self.identity_document(),
            "factor_dataset_ids": canonical,
        }
        values.pop("schema")
        window = values.pop("resolved_window")
        bindings = values.pop("dataset_bindings")
        identity = {
            "schema": "migratory_bird.resolved_run_context.v3",
            **values,
            "dataset_bindings": bindings,
            "resolved_window": window,
        }
        return replace(
            self,
            factor_dataset_ids=canonical,
            run_context_id=sha256_hexdigest(identity),
        )

    def identity_document(self) -> dict[str, object]:
        """Return exactly the fields used by ``run_context_id``.

        Decision frequency, schedule identity and evaluation cohort are absent by
        design. Weekly and monthly branches therefore share this exact identity.
        """

        return {
            "schema": "migratory_bird.resolved_run_context.v3",
            "release_key": self.release_key,
            "contract_version": self.contract_version,
            "contract_release_sha256": self.contract_release_sha256,
            "factor_contract_sha256": self.factor_contract_sha256,
            "research_method_contract_sha256": self.research_method_contract_sha256,
            "profile": self.profile,
            "activation_channel": self.activation_channel,
            "market_execution_environment_key": self.market_execution_environment_key,
            "asset_selection_mode": self.asset_selection_mode,
            "market_keys": self.market_keys,
            "instrument_families": self.instrument_families,
            "currencies": self.currencies,
            "universe_key": self.universe_key,
            "universe_definition_id": self.universe_definition_id,
            "asset_pool_revision_id": self.asset_pool_revision_id,
            "asset_pool_release_fingerprint": self.asset_pool_release_fingerprint,
            "quality_gate_id": self.quality_gate_id,
            "membership_revision_id": self.membership_revision_id,
            "data_binding_set_id": self.data_binding_set_id,
            "knowledge_cutoff_at": self.knowledge_cutoff_at,
            "calendar_revision_id": self.calendar_revision_id,
            "factor_dataset_ids": self.factor_dataset_ids,
            "available_security_sids": self.available_security_sids,
            "security_asset_states": tuple(
                item.identity_document() for item in self.security_asset_states
            ),
            "calendar_keys": self.calendar_keys,
            "history_dataset_roles": self.history_dataset_roles,
            "result_dataset_roles": self.result_dataset_roles,
            "dataset_bindings": tuple(item.identity_document() for item in self.dataset_bindings),
            "resolved_window": self.window.identity_document(),
            "lifecycle_events": tuple(item.identity_document() for item in self.lifecycle_events),
        }


class ResolvedRunInputs:
    """Run-local views admitted through one exact Asset Pool boundary.

    ``valuation_market`` is the Asset-population view used by every upstream feature
    computation. ``execution_market()`` is a second projection of that same
    immutable Dataset revision and may only be consumed by portfolio accounting
    or by the Model target builder for outcome prices. Keeping it outside
    ``roles`` prevents it from masquerading as another bound Dataset.
    """

    __slots__ = ("_context", "_execution_market", "_frames")

    def __init__(
        self,
        *,
        context: ResolvedRunContext,
        frames: Mapping[str, pd.DataFrame],
        execution_market: pd.DataFrame | None = None,
        _take_ownership: bool = False,
    ) -> None:
        expected = {item.dataset_role for item in context.dataset_bindings}
        if set(frames) != expected or not set(_REQUIRED_DATASET_ROLES).issubset(frames):
            raise RunContextError("run_input_bundle_roles_differ_from_context")
        self._context = context
        self._frames = (
            dict(frames)
            if _take_ownership
            else {role: frame.copy(deep=True) for role, frame in frames.items()}
        )
        source = self._frames["valuation_market"] if execution_market is None else execution_market
        self._execution_market = source if _take_ownership else source.copy(deep=True)

    @property
    def context(self) -> ResolvedRunContext:
        return self._context

    @property
    def roles(self) -> tuple[str, ...]:
        return tuple(sorted(self._frames))

    def frame(self, role: str) -> pd.DataFrame:
        try:
            return self._frames[role].copy(deep=True)
        except KeyError as error:
            raise RunContextError(f"run_input_bundle_role_not_loaded:{role}") from error

    def execution_market(self) -> pd.DataFrame:
        """Return the held/traded-Security projection for Backtest or target outcomes."""

        return self._execution_market.copy(deep=True)

    def _frame_view(self, role: str) -> pd.DataFrame:
        """Borrow an immutable run-owned frame inside the v0.24 runtime only."""

        try:
            return self._frames[role]
        except KeyError as error:
            raise RunContextError(f"run_input_bundle_role_not_loaded:{role}") from error

    def _execution_market_view(self) -> pd.DataFrame:
        """Borrow the immutable execution view inside the v0.24 runtime only."""

        return self._execution_market

    def bind_factor_context(self, context: ResolvedRunContext) -> ResolvedRunInputs:
        """Carry the same loaded frames into the exact post-Factor context."""

        if not context.factor_dataset_ids:
            raise RunContextError("run_input_factor_context_has_no_factor_revisions")
        expected = self._context.bind_factor_dataset_ids(context.factor_dataset_ids)
        if expected != context:
            raise RunContextError("run_input_factor_context_differs_from_resolved_inputs")
        rebound = object.__new__(ResolvedRunInputs)
        rebound._context = context
        rebound._frames = self._frames
        rebound._execution_market = self._execution_market
        return rebound


@dataclass(frozen=True, slots=True)
class RunInputLoadDiagnostic:
    """One exact input-bundle load observation for runtime diagnostics."""

    run_context_id: str
    reused: bool
    loaded_role_count: int
    total_role_count: int
    elapsed_seconds: float


@dataclass(frozen=True, slots=True)
class RunInputLoadResult:
    inputs: ResolvedRunInputs
    diagnostic: RunInputLoadDiagnostic


InputLoadProgress = Callable[[int, int], None]


class RunContextService:
    """Resolve and load the sole v0.24 input context for downstream execution."""

    def __init__(
        self,
        asset_pool: _AssetPoolBoundary,
        *,
        project_root: Path,
        data_root: Path,
        maximum_cached_input_bundles: int = 1,
    ) -> None:
        if maximum_cached_input_bundles < 1:
            raise ValueError("maximum_cached_input_bundles_must_be_positive")
        self._asset_pool = asset_pool
        self._project_root = project_root.resolve()
        self._data_root = data_root.resolve()
        self._maximum_cached_input_bundles = maximum_cached_input_bundles
        self._input_cache: OrderedDict[str, ResolvedRunInputs] = OrderedDict()
        self._input_cache_lock = threading.RLock()

    @classmethod
    def from_asset_pool_service(
        cls,
        asset_pool: AssetPoolService,
        *,
        project_root: Path,
        data_root: Path,
        maximum_cached_input_bundles: int = 1,
    ) -> RunContextService:
        """Name the only production data gateway explicitly at construction."""

        return cls(
            asset_pool,
            project_root=project_root,
            data_root=data_root,
            maximum_cached_input_bundles=maximum_cached_input_bundles,
        )

    def resolve(self, request: RunContextRequest) -> ResolvedRunContext:
        current = current_release_manifest()
        release = validate_current_release_repository(self._project_root)
        component_hashes = {item.kind: item.sha256 for item in release.components}
        pool = self._asset_pool.resolve(
            profile=request.profile,
            activation_channel=request.activation_channel,
            asset_pool_revision_id=request.asset_pool_revision_id,
        )
        _validate_pool(pool, request=request)
        bindings = tuple(
            sorted(
                (
                    RunDatasetBinding(
                        dataset_role=item.dataset_role,
                        data_category=item.data_category,
                        dataset_key=item.dataset_key,
                        dataset_revision_id=item.dataset_revision_id,
                        revision_fingerprint=item.revision_fingerprint,
                        quality_assessment_id=item.quality_assessment_id,
                    )
                    for item in pool.bindings
                    if item.dataset_role
                    in set(request.history_dataset_roles) | set(request.result_dataset_roles)
                ),
                key=lambda item: item.dataset_role,
            )
        )
        factor_dataset_ids = tuple(sorted(set(request.factor_dataset_ids), key=str))
        available_security_sids = _selected_security_sids(pool, request=request)
        visible = frozenset(available_security_sids)
        try:
            runtime_scope = pool.runtime_scope(visible_security_sids=visible)
        except ValueError as error:
            raise RunContextError(str(error)) from error
        try:
            market_environment = resolve_market_execution_environment(runtime_scope)
        except MarketExecutionEnvironmentError as error:
            raise RunContextError(str(error)) from error
        security_asset_states = _security_asset_states(pool, visible=visible)
        calendar_keys = tuple(
            sorted(
                {
                    item.calendar_key
                    for item in pool.asset_states
                    if item.population_available and item.security_sid in visible
                }
            )
        )
        values: dict[str, object] = {
            "release_key": release.release_key,
            "contract_version": release.contract_version,
            "contract_release_sha256": current.contract_release.manifest_sha256,
            "factor_contract_sha256": component_hashes["factors"],
            "research_method_contract_sha256": component_hashes["research_methods"],
            "profile": pool.profile,
            "activation_channel": pool.activation_channel,
            "market_execution_environment_key": market_environment.environment_key,
            "asset_selection_mode": request.asset_selection_mode,
            "market_keys": runtime_scope.market_keys,
            "instrument_families": runtime_scope.instrument_families,
            "currencies": runtime_scope.currencies,
            "universe_key": runtime_scope.universe_key,
            "universe_definition_id": pool.universe_definition_id,
            "asset_pool_revision_id": pool.asset_pool_revision_id,
            "asset_pool_release_fingerprint": pool.release_fingerprint,
            "quality_gate_id": pool.quality_gate_id,
            "membership_revision_id": pool.membership_revision_id,
            "data_binding_set_id": pool.data_binding_set_id,
            "knowledge_cutoff_at": pool.knowledge_cutoff_at,
            "calendar_revision_id": pool.binding("calendar").dataset_revision_id,
            "factor_dataset_ids": factor_dataset_ids,
            "available_security_sids": available_security_sids,
            "security_asset_states": security_asset_states,
            "calendar_keys": calendar_keys,
            "history_dataset_roles": request.history_dataset_roles,
            "result_dataset_roles": request.result_dataset_roles,
            "dataset_bindings": bindings,
            "window": request.window,
            "lifecycle_events": _lifecycle_events(pool, visible=visible),
        }
        identity = _identity_document(values)
        return ResolvedRunContext(
            run_context_id=sha256_hexdigest(identity),
            head_generation_at_resolution=pool.head_generation,
            **values,  # type: ignore[arg-type]
        )

    def load_required_inputs(self, context: ResolvedRunContext) -> ResolvedRunInputs:
        """Re-pin the release and load every role bound by the exact Asset Pool."""

        return self.load_required_inputs_with_diagnostic(context).inputs

    def load_required_inputs_with_diagnostic(
        self,
        context: ResolvedRunContext,
        *,
        on_progress: InputLoadProgress | None = None,
    ) -> RunInputLoadResult:
        """Load or reuse an exact immutable bundle and expose role-level progress.

        The cache key is the complete ``run_context_id`` rather than a date or
        frequency shortcut.  Holding the lock through the first load is an
        intentional single-flight boundary: two callers can never build two
        mutable copies for the same frozen lineage.
        """

        callback = on_progress or (lambda _completed, _total: None)
        total_roles = len(context.dataset_bindings)
        started = perf_counter()
        with self._input_cache_lock:
            cached = self._input_cache.get(context.run_context_id)
            if cached is not None:
                if cached.context != context:
                    raise RunContextError("run_input_cache_identity_collision")
                self._input_cache.move_to_end(context.run_context_id)
                callback(total_roles, total_roles)
                return RunInputLoadResult(
                    inputs=cached,
                    diagnostic=RunInputLoadDiagnostic(
                        run_context_id=context.run_context_id,
                        reused=True,
                        loaded_role_count=total_roles,
                        total_role_count=total_roles,
                        elapsed_seconds=perf_counter() - started,
                    ),
                )

            inputs = self._load_required_inputs_uncached(
                context,
                on_progress=callback,
            )
            self._input_cache[context.run_context_id] = inputs
            self._input_cache.move_to_end(context.run_context_id)
            while len(self._input_cache) > self._maximum_cached_input_bundles:
                self._input_cache.popitem(last=False)
            return RunInputLoadResult(
                inputs=inputs,
                diagnostic=RunInputLoadDiagnostic(
                    run_context_id=context.run_context_id,
                    reused=False,
                    loaded_role_count=total_roles,
                    total_role_count=total_roles,
                    elapsed_seconds=perf_counter() - started,
                ),
            )

    def evict_required_inputs(self, run_context_id: str) -> bool:
        """Release a transient input bundle with its owning experiment session."""

        with self._input_cache_lock:
            return self._input_cache.pop(run_context_id, None) is not None

    def _load_required_inputs_uncached(
        self,
        context: ResolvedRunContext,
        *,
        on_progress: InputLoadProgress,
    ) -> ResolvedRunInputs:
        """Re-pin and load one exact bundle without exposing a second reader path."""

        pool = self._asset_pool.resolve(
            profile=context.profile,
            activation_channel=context.activation_channel,
            asset_pool_revision_id=context.asset_pool_revision_id,
        )
        _require_same_pool(context, pool)
        frames: dict[str, pd.DataFrame] = {}
        execution_market: pd.DataFrame | None = None
        total_roles = len(context.dataset_bindings)
        for ordinal, role in enumerate(
            (item.dataset_role for item in context.dataset_bindings),
            start=1,
        ):
            required_start = _dataset_read_start(
                context,
                role=role,
                binding_coverage_start=pool.binding(role).coverage_start,
            )
            if role == "valuation_market":
                valuation = self._asset_pool.load_valuation_views(
                    pool,
                    data_root=self._data_root,
                    start=required_start,
                    end=context.window.result_end_session,
                )
                frames[role] = _slice_frame(
                    _filter_security_frame(
                        valuation.population,
                        allowed=context.available_security_sids,
                    ),
                    role=role,
                    context=context,
                    required_start=required_start,
                )
                execution_market = _slice_frame(
                    _filter_security_frame(
                        valuation.execution,
                        allowed=_execution_security_sids(context),
                    ),
                    role="execution_market",
                    context=context,
                    required_start=required_start,
                )
                on_progress(ordinal, total_roles)
                continue
            reference_security_key, dataset_subject_key = _dataset_subject_selector(
                context,
                role=role,
            )
            frames[role] = _slice_frame(
                self._asset_pool.load_dataset(
                    pool,
                    role=role,
                    data_root=self._data_root,
                    enforce_asset_state=True,
                    start=required_start,
                    end=context.window.result_end_session,
                    reference_security_key=reference_security_key,
                    dataset_subject_key=dataset_subject_key,
                ),
                role=role,
                context=context,
                required_start=required_start,
            )
            on_progress(ordinal, total_roles)
        if execution_market is None:
            raise RunContextError("run_context_execution_market_was_not_loaded")
        return ResolvedRunInputs(
            context=context,
            frames=frames,
            execution_market=execution_market,
            _take_ownership=True,
        )


def _identity_document(values: Mapping[str, object]) -> dict[str, object]:
    bindings = values["dataset_bindings"]
    window = values["window"]
    if not isinstance(bindings, tuple) or not isinstance(window, ResolvedRunWindow):
        raise TypeError("run context identity values are malformed")
    return {
        "schema": "migratory_bird.resolved_run_context.v3",
        **{
            key: value for key, value in values.items() if key not in {"dataset_bindings", "window"}
        },
        "dataset_bindings": tuple(item.identity_document() for item in bindings),
        "resolved_window": window.identity_document(),
    }


def _validate_pool(pool: ResolvedAssetPool, *, request: RunContextRequest) -> None:
    if pool.profile != request.profile or pool.activation_channel != request.activation_channel:
        raise RunContextError("run_context_asset_pool_scope_differs_from_request")
    if (
        request.asset_pool_revision_id is not None
        and pool.asset_pool_revision_id != request.asset_pool_revision_id
    ):
        raise RunContextError("run_context_pinned_asset_pool_revision_differs")
    if pool.knowledge_cutoff_at.tzinfo is None or pool.knowledge_cutoff_at.utcoffset() is None:
        raise RunContextError("run_context_asset_pool_knowledge_cutoff_is_naive")
    if not pool.available_security_sids:
        raise RunContextError("run_context_asset_pool_has_no_available_securities")
    canonical_selection = tuple(sorted(set(request.selected_security_sids), key=str))
    if canonical_selection != request.selected_security_sids:
        raise RunContextError("run_context_selected_security_ids_are_not_canonical")
    if request.asset_selection_mode == "all_pool" and canonical_selection:
        raise RunContextError("run_context_all_pool_selection_must_not_repeat_ids")
    if request.asset_selection_mode == "subset":
        if not canonical_selection:
            raise RunContextError("run_context_subset_selection_is_empty")
        if not set(canonical_selection).issubset(pool.available_security_sids):
            raise RunContextError("run_context_subset_escapes_asset_pool")
    if len(request.factor_dataset_ids) != len(set(request.factor_dataset_ids)):
        raise RunContextError("run_context_factor_dataset_revision_is_duplicated")
    if request.history_dataset_roles != tuple(sorted(set(request.history_dataset_roles))):
        raise RunContextError("run_context_history_dataset_roles_are_not_canonical")
    if request.result_dataset_roles != tuple(sorted(set(request.result_dataset_roles))):
        raise RunContextError("run_context_result_dataset_roles_are_not_canonical")
    if not {"calendar", "valuation_market"}.issubset(request.history_dataset_roles):
        raise RunContextError("run_context_history_dataset_roles_are_incomplete")
    if not set(_REQUIRED_DATASET_ROLES).issubset(request.result_dataset_roles):
        raise RunContextError("run_context_result_dataset_roles_are_incomplete")
    if not (
        pool.coverage_start
        <= request.window.input_history_start
        <= request.window.result_end_session
        <= pool.coverage_end
    ):
        raise RunContextError("run_context_window_exceeds_asset_pool_coverage")
    required_roles = tuple(
        sorted(set(request.history_dataset_roles) | set(request.result_dataset_roles))
    )
    for role in required_roles:
        try:
            binding = pool.binding(role)
        except LookupError as error:
            raise RunContextError(
                f"run_context_required_asset_pool_binding_is_missing:{role}"
            ) from error
        required_start = (
            request.window.input_history_start
            if role in request.history_dataset_roles
            else request.window.requested_start
        )
        coverage_is_complete = (
            binding.coverage_start
            <= required_start
            <= request.window.result_end_session
            <= binding.coverage_end
        )
        if not coverage_is_complete:
            raise RunContextError(f"run_context_window_exceeds_dataset_coverage:{role}")


def _require_same_pool(context: ResolvedRunContext, pool: ResolvedAssetPool) -> None:
    visible = frozenset(context.available_security_sids)
    if not visible.issubset(pool.available_security_sids):
        raise RunContextError("run_context_asset_pool_changed_after_resolution:selection")
    if context.asset_selection_mode == "all_pool" and visible != pool.available_security_sids:
        raise RunContextError("run_context_asset_pool_changed_after_resolution:selection")
    runtime_scope = pool.runtime_scope(visible_security_sids=visible)
    try:
        require_market_execution_environment(
            context.market_execution_environment_key,
            runtime_scope,
        )
    except MarketExecutionEnvironmentError as error:
        raise RunContextError(str(error)) from error
    observed = {
        "universe_key": runtime_scope.universe_key,
        "universe_definition_id": pool.universe_definition_id,
        "asset_pool_revision_id": pool.asset_pool_revision_id,
        "asset_pool_release_fingerprint": pool.release_fingerprint,
        "quality_gate_id": pool.quality_gate_id,
        "membership_revision_id": pool.membership_revision_id,
        "data_binding_set_id": pool.data_binding_set_id,
        "knowledge_cutoff_at": pool.knowledge_cutoff_at,
        "available_security_sids": tuple(sorted(visible, key=str)),
        "market_keys": runtime_scope.market_keys,
        "instrument_families": runtime_scope.instrument_families,
        "currencies": runtime_scope.currencies,
        "security_asset_states": _security_asset_states(pool, visible=visible),
        "calendar_keys": tuple(
            sorted(
                {
                    item.calendar_key
                    for item in pool.asset_states
                    if item.population_available and item.security_sid in visible
                }
            )
        ),
        "history_dataset_roles": context.history_dataset_roles,
        "result_dataset_roles": context.result_dataset_roles,
        "dataset_bindings": tuple(
            sorted(
                (
                    RunDatasetBinding(
                        dataset_role=item.dataset_role,
                        data_category=item.data_category,
                        dataset_key=item.dataset_key,
                        dataset_revision_id=item.dataset_revision_id,
                        revision_fingerprint=item.revision_fingerprint,
                        quality_assessment_id=item.quality_assessment_id,
                    )
                    for item in pool.bindings
                    if item.dataset_role
                    in set(context.history_dataset_roles) | set(context.result_dataset_roles)
                ),
                key=lambda item: item.dataset_role,
            )
        ),
        "lifecycle_events": _lifecycle_events(pool, visible=visible),
    }
    for field_name, value in observed.items():
        if getattr(context, field_name) != value:
            raise RunContextError(f"run_context_asset_pool_changed_after_resolution:{field_name}")


def _slice_frame(
    frame: pd.DataFrame,
    *,
    role: str,
    context: ResolvedRunContext,
    required_start: date,
) -> pd.DataFrame:
    time_axis = "session_date" if "session_date" in frame.columns else "observation_date"
    if time_axis not in frame.columns:
        raise RunContextError(f"run_context_dataset_has_no_time_axis:{role}")
    sessions = pd.to_datetime(frame[time_axis], errors="raise")
    selected = frame.loc[
        (sessions >= pd.Timestamp(required_start))
        & (sessions <= pd.Timestamp(context.window.result_end_session))
    ].copy()
    if selected.empty:
        raise RunContextError(f"run_context_dataset_is_empty_in_window:{role}")
    if role in {"valuation_market", "execution_market"}:
        if "security_sid" not in selected.columns:
            raise RunContextError(f"run_context_{role}_has_no_security_sid")
        observed = {uuid.UUID(str(value)) for value in selected["security_sid"].drop_duplicates()}
        allowed = (
            set(_execution_security_sids(context))
            if role == "execution_market"
            else set(context.available_security_sids)
        )
        if not observed.issubset(allowed):
            raise RunContextError(f"run_context_{role}_escaped_asset_pool")
    if role == "calendar":
        if "calendar_key" not in selected.columns:
            raise RunContextError("run_context_calendar_has_no_calendar_key")
        observed_calendars = set(selected["calendar_key"].astype(str))
        if not set(context.calendar_keys).issubset(observed_calendars):
            raise RunContextError("run_context_calendar_does_not_cover_asset_pool")
    identity_order = (
        "security_sid",
        "listing_sid",
        "series_key",
        "calendar_key",
        "session_date",
        "observation_date",
        "available_date",
    )
    sort_columns = [column for column in identity_order if column in selected.columns]
    return selected.sort_values(sort_columns, kind="mergesort").reset_index(drop=True)


def _dataset_read_start(
    context: ResolvedRunContext,
    *,
    role: str,
    binding_coverage_start: date,
) -> date:
    if role in context.history_dataset_roles:
        return context.window.input_history_start
    if context.binding(role).data_category == "rate_observation":
        # Cash accrual selects the latest rate publicly available at each
        # interval start. Preserve this small scalar Series prefix so the
        # requested start has a legal as-of observation without turning the
        # reserve rate into a factor-warmup dependency.
        return binding_coverage_start
    return context.window.requested_start


def _dataset_subject_selector(
    context: ResolvedRunContext,
    *,
    role: str,
) -> tuple[str | None, str | None]:
    """Resolve one reference subject from frozen registries, never role-name guesses."""

    methods = current_research_method_registry()
    environment = methods.market_environment(
        context.market_execution_environment_key
    )
    if role == environment.benchmark_dataset_role:
        benchmark_key = environment.benchmark_subject_security_key
        if benchmark_key is None:
            raise RunContextError(
                "run_context_environment_benchmark_subject_is_not_configured"
            )
        # The selected market environment owns the result benchmark.  Global
        # Factor bindings may contain market-specific reference fields (for
        # example SPY context Factors), but they must never override or make
        # another environment's benchmark subject ambiguous.
        return benchmark_key, None
    selectors: set[tuple[str, str]] = set()
    for binding in load_factor_registry().input_contract.input_bindings:
        if binding.dataset_role != role:
            continue
        if binding.subject_security_key is not None:
            selectors.add(("reference_security_key", binding.subject_security_key))
        if binding.dataset_subject_key is not None:
            selectors.add(("dataset_subject_key", binding.dataset_subject_key))
    for allocation in methods.defense_allocation_policies:
        accrual = allocation.reserve_balance.accrual_policy
        if accrual.dataset_role == role:
            selectors.add(("dataset_subject_key", accrual.series_key))
    if len(selectors) > 1:
        raise RunContextError(
            f"run_context_dataset_role_has_ambiguous_subject_selector:{role}"
        )
    if not selectors:
        return None, None
    selector, value = selectors.pop()
    if selector == "reference_security_key":
        return value, None
    return None, value


def _selected_security_sids(
    pool: ResolvedAssetPool,
    *,
    request: RunContextRequest,
) -> tuple[uuid.UUID, ...]:
    if request.asset_selection_mode == "all_pool":
        values = pool.available_security_sids
    else:
        values = frozenset(request.selected_security_sids)
    return tuple(sorted(values, key=str))


def _security_asset_states(
    pool: ResolvedAssetPool,
    *,
    visible: frozenset[uuid.UUID],
) -> tuple[RunSecurityAssetState, ...]:
    return tuple(
        sorted(
            (
                RunSecurityAssetState(
                    security_sid=item.security_sid,
                    listing_sid=item.listing_sid,
                    security_key=item.security_key,
                    market_key=item.market_key,
                    instrument_family=item.instrument_family,
                    currency=item.currency,
                    calendar_key=item.calendar_key,
                    effective_from=item.effective_from,
                    effective_to=item.effective_to,
                    is_member=item.is_member,
                    has_usable_market_data=item.has_usable_market_data,
                    is_tradable=item.is_tradable,
                    valuation_state=item.valuation_state,
                    reason_codes=item.reason_codes,
                )
                for item in pool.asset_states
                if item.security_sid in visible
            ),
            key=lambda item: (
                str(item.security_sid),
                str(item.listing_sid),
                item.effective_from or date.min,
                item.effective_to or date.max,
                item.calendar_key,
                item.market_key,
                item.instrument_family,
                item.currency,
            ),
        )
    )


def _lifecycle_events(
    pool: ResolvedAssetPool,
    *,
    visible: frozenset[uuid.UUID],
) -> tuple[RunLifecycleEvent, ...]:
    return tuple(
        RunLifecycleEvent(
            lifecycle_event_id=item.lifecycle_event_id,
            lifecycle_revision_id=item.lifecycle_revision_id,
            security_sid=item.security_sid,
            event_type=item.event_type,
            known_at=item.known_at,
            effective_session=item.effective_session,
            last_trading_session=item.last_trading_session,
            settlement_session=item.settlement_session,
            settlement_document=item.settlement_document,
            evidence_fingerprint=item.evidence_fingerprint,
        )
        for item in pool.lifecycle_events
        if item.security_sid in visible
    )


def _execution_security_sids(context: ResolvedRunContext) -> tuple[uuid.UUID, ...]:
    values = set(context.available_security_sids)
    for event in context.lifecycle_events:
        document = event.settlement_document
        if not isinstance(document, dict):
            continue
        legs = document.get("settlement_legs")
        if not isinstance(legs, list):
            continue
        for leg in legs:
            if not isinstance(leg, dict) or leg.get("target_security_id") is None:
                continue
            values.add(uuid.UUID(str(leg["target_security_id"])))
    return tuple(sorted(values, key=str))


def _filter_security_frame(
    frame: pd.DataFrame,
    *,
    allowed: tuple[uuid.UUID, ...],
) -> pd.DataFrame:
    if "security_sid" not in frame.columns:
        raise RunContextError("run_context_market_frame_has_no_security_sid")
    allowed_text = {str(value) for value in allowed}
    return frame.loc[frame["security_sid"].astype(str).isin(allowed_text)].copy()
