"""Production refresh -> pinned Factor inputs -> daily Product timing publication.

Composition is explicit. This module does not start a poller, migrate storage, select
a database, or activate a candidate release. The release composition root supplies
the registered products, exact plan resolver and parent recommendation boundary.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from threading import RLock
from typing import Protocol
from uuid import UUID

import pandas as pd
from sqlalchemy import Engine, select

from style_rotation.catalog.products import RotationParentCandidateSeed
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.refresh.production_current import (
    ProductionCurrentRefreshBoundary,
    ProductionCurrentRefreshResult,
)
from style_rotation.experiment.run_context import RunContextRequest, RunContextService
from style_rotation.experiment.schedule import next_market_session
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
)
from style_rotation.persistence.v024_schema import V024_METADATA
from style_rotation.product.persistence import (
    ProductRecommendationMember,
    ProductRecommendationRecord,
)
from style_rotation.product.timing import (
    ProductParentTarget,
    ProductTimingConfiguration,
    ProductTimingDailyRecord,
    ProductTimingInputLineage,
    ProductTimingRuntime,
    ProductTimingStore,
    TimingProductError,
)
from style_rotation.product.timing_inputs import product_timing_stream_from_factors
from style_rotation.strategy.timing_runtime import MarketTimingStream


@dataclass(frozen=True)
class TimingProductBinding:
    product_key: str
    product_version_id: UUID
    activation_channel: str
    parent_product_version_id: UUID
    input_activation_channel: str | None = None

    @property
    def factor_activation_channel(self) -> str:
        """The timing anchor may belong to a different pool than the parent rotation."""
        return self.input_activation_channel or self.activation_channel


@dataclass(frozen=True)
class TimingParentRecommendation:
    """A copied parent snapshot with its immutable producer configuration identity."""

    configuration_fingerprint: str
    recommendation: ProductRecommendationRecord


def parent_target_from_recommendation(
    source: TimingParentRecommendation,
    configuration: ProductTimingConfiguration,
    binding: TimingProductBinding,
) -> ProductParentTarget:
    recommendation = source.recommendation
    if (
        source.configuration_fingerprint != configuration.parent_configuration_fingerprint
        or recommendation.product_version_id != binding.parent_product_version_id
    ):
        raise TimingProductError("timing_parent_producer_binding_differs")
    # A parent must be the unscaled rotation target, never an already defended target.
    if any(item.member_role == "defense" for item in recommendation.members):
        raise TimingProductError("timing_parent_contains_another_defense")
    weights = {
        str(item.security_sid): Decimal(str(item.target_weight))
        for item in recommendation.members
        if item.member_role == "risk" and item.security_sid is not None
    }
    if not weights:
        raise TimingProductError("timing_parent_has_no_risk_population")
    if len(weights) != sum(item.member_role == "risk" for item in recommendation.members):
        raise TimingProductError("timing_parent_security_population_is_invalid")
    excess = sum(weights.values(), Decimal(0)) - 1
    if excess > Decimal("1e-12"):
        raise TimingProductError("timing_parent_exceeds_capital_budget")
    if excess > 0:
        largest = max(weights, key=lambda key: (weights[key], key))
        weights[largest] -= excess
    return ProductParentTarget(
        target_id=recommendation.recommendation_fingerprint,
        source_configuration_fingerprint=source.configuration_fingerprint,
        decision_session=recommendation.decision_session,
        known_at=recommendation.data_known_at,
        asset_weights=tuple(sorted(weights.items())),
    )


@dataclass(frozen=True)
class ProductionTimingBatch:
    stream: MarketTimingStream
    calendar: tuple[date, ...]
    calendar_revision_id: UUID
    asset_pool_revision_id: UUID
    quality_gate_id: UUID
    parents: tuple[TimingParentRecommendation, ...]


class TimingParentSource(Protocol):
    def recommendations(
        self,
        binding: TimingProductBinding,
        *,
        start: date,
        end: date,
    ) -> tuple[TimingParentRecommendation, ...]: ...


class ProductionTimingSource(Protocol):
    def load(
        self,
        binding: TimingProductBinding,
        configuration: ProductTimingConfiguration,
        refresh: ProductionCurrentRefreshResult,
    ) -> ProductionTimingBatch: ...


class SqlTimingParentSource:
    """Read immutable Product-owned parent snapshots, never an ephemeral experiment head.

    The promoted parent must carry a typed rotation_parent document. Legacy products
    without it are rejected rather than guessed from names or current registry defaults.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def recommendations(
        self,
        binding: TimingProductBinding,
        *,
        start: date,
        end: date,
    ) -> tuple[TimingParentRecommendation, ...]:
        version = V024_METADATA.tables["product.product_version"]
        snapshot = V024_METADATA.tables["product.recommendation"]
        member = V024_METADATA.tables["product.recommendation_member"]
        with self._engine.connect() as connection:
            configuration = connection.execute(
                select(version.c.resolved_configuration).where(
                    version.c.product_version_id == binding.parent_product_version_id,
                )
            ).scalar_one()
            if not isinstance(configuration, dict) or "rotation_parent" not in configuration:
                raise TimingProductError("timing_parent_frozen_configuration_is_absent")
            frozen = RotationParentCandidateSeed.model_validate(configuration["rotation_parent"])
            fingerprint = sha256_hexdigest(frozen.model_dump(mode="json"))
            rows = (
                connection.execute(
                    select(snapshot)
                    .where(
                        snapshot.c.product_version_id == binding.parent_product_version_id,
                        snapshot.c.decision_session >= start,
                        snapshot.c.decision_session <= end,
                    )
                    .order_by(snapshot.c.decision_session)
                )
                .mappings()
                .all()
            )
            result: list[TimingParentRecommendation] = []
            for row in rows:
                members = (
                    connection.execute(
                        select(member)
                        .where(
                            member.c.product_recommendation_id == row["product_recommendation_id"],
                        )
                        .order_by(member.c.member_role, member.c.member_key)
                    )
                    .mappings()
                    .all()
                )
                record = ProductRecommendationRecord.model_validate(
                    {
                        **{
                            key: row[key]
                            for key in ProductRecommendationRecord.model_fields
                            if key != "members"
                        },
                        "members": [
                            {key: item[key] for key in ProductRecommendationMember.model_fields}
                            for item in members
                        ],
                    }
                )
                if record.recommendation_fingerprint != row["recommendation_fingerprint"]:
                    raise TimingProductError("timing_parent_recommendation_payload_is_corrupt")
                result.append(TimingParentRecommendation(fingerprint, record))
            return tuple(result)


class CanonicalProductionTimingSource:
    """Use the existing passed Asset Pool gateway and ordinary Factor materializer."""

    def __init__(
        self,
        *,
        run_contexts: RunContextService,
        factors: FactorMaterializationService,
        plan_factory: Callable[
            [ProductTimingConfiguration, ProductionCurrentRefreshResult], RunContextRequest
        ],
        parents: TimingParentSource,
        recover_parents: Callable[
            [TimingProductBinding, tuple[date, ...], tuple[TimingParentRecommendation, ...]], None
        ]
        | None = None,
    ) -> None:
        self._contexts = run_contexts
        self._factors = factors
        self._plan_factory = plan_factory
        self._parents = parents
        self._recover_parents = recover_parents

    def load(
        self,
        binding: TimingProductBinding,
        configuration: ProductTimingConfiguration,
        refresh: ProductionCurrentRefreshResult,
    ) -> ProductionTimingBatch:
        completed = date.fromisoformat(refresh.target_session)
        request = self._plan_factory(configuration, refresh)
        if (
            request.profile != "production_current"
            or request.activation_channel != binding.factor_activation_channel
            or request.window.result_end_session != completed
            or request.window.input_history_start > configuration.history_start_session
            or request.asset_selection_mode != "subset"
            or request.selected_security_sids != (configuration.anchor_security_sid,)
        ):
            raise TimingProductError("timing_production_plan_is_not_exact_anchor_history")
        context = self._contexts.resolve(request)
        if (
            context.contract_release_sha256 != configuration.contract_release_sha256
            or context.head_generation_at_resolution != refresh.head_generation
        ):
            raise TimingProductError("timing_production_head_or_release_changed")
        inputs = self._contexts.load_required_inputs(context)
        result = self._factors.materialize(
            inputs,
            FactorMaterializationRequest(
                definition_ids=(configuration.factor_definition_id,),
                materialization_start=configuration.history_start_session,
                materialization_end=completed,
            ),
        )
        frame = inputs._frame_view("calendar")
        frame = frame.loc[frame["calendar_key"].isin(context.calendar_keys)].copy()
        frame["session_date"] = pd.to_datetime(frame["session_date"]).dt.date
        frame = frame.loc[
            frame["session_date"].between(configuration.history_start_session, completed)
        ]
        if len(context.calendar_keys) != 1 or frame.duplicated("session_date").any():
            raise TimingProductError("timing_anchor_calendar_is_not_unique")
        frame = frame.sort_values("session_date")
        sessions = tuple(frame["session_date"])
        if not sessions or sessions[-1] != completed:
            raise TimingProductError("timing_calendar_does_not_reach_refreshed_close")
        # Reuse the Product scheduler's exchange-session projection; no future Bar is invented.
        if len(context.market_keys) != 1:
            raise TimingProductError("timing_anchor_market_is_not_unique")
        following = next_market_session(market_key=context.market_keys[0], after=completed)
        cutoffs = {
            row.session_date: pd.Timestamp(row.close_at_utc).to_pydatetime()
            for row in frame.itertuples(index=False)
        }
        stream = product_timing_stream_from_factors(configuration, result, decision_cutoffs=cutoffs)
        parents = self._parents.recommendations(
            binding,
            start=configuration.history_start_session,
            end=completed,
        )
        if self._recover_parents is not None:
            self._recover_parents(binding, (*sessions, following), parents)
            parents = self._parents.recommendations(
                binding,
                start=configuration.history_start_session,
                end=completed,
            )
        return ProductionTimingBatch(
            stream,
            (*sessions, following),
            context.calendar_revision_id,
            context.asset_pool_revision_id,
            context.quality_gate_id,
            parents,
        )


@dataclass(frozen=True)
class TimingServiceRunResult:
    product_key: str
    product_version_id: UUID
    refreshed_session: date
    published_sessions: tuple[date, ...]
    current: ProductTimingDailyRecord
    reused: bool


class ProductTimingService:
    """One callable service for the operator endpoint and scheduled polling."""

    def __init__(
        self,
        *,
        store: ProductTimingStore,
        refresh: ProductionCurrentRefreshBoundary,
        source: ProductionTimingSource,
        bindings: Mapping[str, TimingProductBinding],
        before_run: Callable[[TimingProductBinding], None] | None = None,
    ) -> None:
        self.store = store
        self._refresh = refresh
        self._source = source
        self._bindings = dict(bindings)
        self._before_run = before_run
        self._lock = RLock()
        if any(key != binding.product_key for key, binding in self._bindings.items()):
            raise TimingProductError("timing_service_product_key_differs")
        versions = [binding.product_version_id for binding in self._bindings.values()]
        if len(set(versions)) != len(versions):
            raise TimingProductError("timing_service_version_has_multiple_product_keys")
        if any(
            binding.product_version_id == binding.parent_product_version_id
            for binding in self._bindings.values()
        ):
            raise TimingProductError("timing_product_cannot_consume_its_own_recommendations")

    def product_keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._bindings))

    def product_version(self, product_key: str) -> UUID:
        return self._binding(product_key).product_version_id

    def _binding(self, product_key: str) -> TimingProductBinding:
        try:
            return self._bindings[product_key]
        except KeyError as error:
            raise TimingProductError("timing_product_is_not_registered") from error

    def current(self, product_key: str) -> ProductTimingDailyRecord | None:
        return self.store.read(self._binding(product_key).product_version_id)

    def run_due(self, product_key: str) -> TimingServiceRunResult:
        with self._lock:
            binding = self._binding(product_key)
            if self._before_run is not None:
                self._before_run(binding)
            configuration = self.store.configuration(binding.product_version_id)
            refresh = self._refresh.ensure_current(binding.factor_activation_channel)
            if (
                refresh.activation_channel != binding.factor_activation_channel
                or refresh.status not in {"already_current", "production_asset_pool_active"}
                or refresh.head_generation < 1
            ):
                raise TimingProductError("timing_refresh_result_is_not_usable")
            completed = date.fromisoformat(refresh.target_session)
            previous = self.current(product_key)
            if previous is not None and previous.decision_session > completed:
                raise TimingProductError("timing_refreshed_close_regressed")
            if previous is not None and previous.decision_session == completed:
                lineage = previous.production_input_lineage
                if lineage is None or lineage.production_head_generation != refresh.head_generation:
                    raise TimingProductError(
                        "timing_completed_session_source_changed_requires_rebuild"
                    )
                return TimingServiceRunResult(
                    product_key, binding.product_version_id, completed, (), previous, True
                )
            batch = self._source.load(binding, configuration, refresh)
            if batch.stream.events[-1].observation.session_date != completed:
                raise TimingProductError("timing_inputs_do_not_reach_refreshed_close")
            parents: dict[date, ProductParentTarget] = {}
            following = dict(zip(batch.calendar[:-1], batch.calendar[1:], strict=True))
            for snapshot in batch.parents:
                parent = parent_target_from_recommendation(snapshot, configuration, binding)
                if parent.decision_session in parents:
                    raise TimingProductError("timing_parent_recommendation_is_not_unique")
                if snapshot.recommendation.effective_session != following.get(
                    parent.decision_session
                ):
                    raise TimingProductError("timing_parent_execution_session_differs")
                parents[parent.decision_session] = parent
            records = ProductTimingRuntime(self.store).run_pending(
                binding.product_version_id,
                stream=batch.stream,
                calendar_revision_id=batch.calendar_revision_id,
                calendar=batch.calendar,
                parents=parents,
                production_input_lineage=ProductTimingInputLineage(
                    asset_pool_revision_id=batch.asset_pool_revision_id,
                    quality_gate_id=batch.quality_gate_id,
                    calendar_revision_id=batch.calendar_revision_id,
                    factor_dataset_revision_id=UUID(batch.stream.binding.factor_series_revision_id),
                    production_head_generation=refresh.head_generation,
                ),
            )
            current = self.current(product_key)
            if current is None or current.decision_session != completed:
                raise TimingProductError("timing_daily_publication_is_incomplete")
            return TimingServiceRunResult(
                product_key,
                binding.product_version_id,
                completed,
                tuple(record.decision_session for record in records),
                current,
                not records,
            )

    def run_pending_products(self) -> dict[str, TimingServiceRunResult | Exception]:
        """A scheduler scan isolates products; one failure cannot suppress its siblings."""
        results: dict[str, TimingServiceRunResult | Exception] = {}
        for key in self.product_keys():
            try:
                results[key] = self.run_due(key)
            except Exception as error:
                results[key] = error
        return results
