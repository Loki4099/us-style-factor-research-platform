"""Explicit rotation dependency ordering and optional local daily timing polling."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path
from threading import Event, Thread
from typing import Protocol
from uuid import UUID

from sqlalchemy import Engine, select

from style_rotation.data.refresh.production_current import (
    ProductionCurrentRefreshBoundary,
    ProductionCurrentRefreshResult,
)
from style_rotation.experiment.run_context import RunContextRequest, RunContextService
from style_rotation.experiment.schedule import schedule_period_is_complete
from style_rotation.factor.materialization import FactorMaterializationService
from style_rotation.persistence.v024_schema import V024_METADATA
from style_rotation.product.rotation_promotion import restore_timing_product_binding
from style_rotation.product.runtime import ProductRecommendationRunResult
from style_rotation.product.timing import (
    ProductTimingConfiguration,
    ProductTimingStore,
    TimingProductError,
)
from style_rotation.product.timing_evidence import TimingEvidenceStore
from style_rotation.product.timing_service import (
    CanonicalProductionTimingSource,
    ProductTimingService,
    SqlTimingParentSource,
    TimingParentRecommendation,
    TimingProductBinding,
)

_DEFINITION = V024_METADATA.tables["product.product_definition"]
_DEPLOYMENT = V024_METADATA.tables["product.deployment"]


class VersionPinnedParentRunner(Protocol):
    def run_due(
        self, product_key: str, *, expected_product_version_id: UUID | None = None
    ) -> ProductRecommendationRunResult: ...

    def run_history(
        self,
        product_key: str,
        *,
        expected_product_version_id: UUID,
        decision_sessions: tuple[date, ...],
    ) -> tuple[ProductRecommendationRunResult, ...]: ...


class RotationParentCoordinator:
    """Attach as ProductTimingService.before_run for both operator and scheduled calls."""

    def __init__(self, engine: Engine, parents: VersionPinnedParentRunner) -> None:
        self._engine = engine
        self._parents = parents

    def __call__(self, binding: TimingProductBinding) -> None:
        parent_key = self._active_parent_key(binding)
        result = self._parents.run_due(
            parent_key,
            expected_product_version_id=binding.parent_product_version_id,
        )
        if (
            result.status != "completed"
            or result.product_key != parent_key
            or result.product_version_id != binding.parent_product_version_id
            or result.product_recommendation_id is None
        ):
            raise TimingProductError("rotation_parent_recommendation_is_not_ready")

    def _active_parent_key(self, binding: TimingProductBinding) -> str:
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    select(
                        _DEFINITION.c.product_key,
                        _DEPLOYMENT.c.deployed_product_version_id,
                    )
                    .join(
                        _DEPLOYMENT,
                        _DEPLOYMENT.c.product_definition_id == _DEFINITION.c.product_definition_id,
                    )
                    .where(
                        _DEPLOYMENT.c.lifecycle_state == "active",
                        _DEPLOYMENT.c.deployed_product_version_id.in_(
                            (binding.product_version_id, binding.parent_product_version_id)
                        ),
                    )
                )
                .mappings()
                .all()
            )
        active = {row["deployed_product_version_id"]: str(row["product_key"]) for row in rows}
        if (
            binding.product_version_id == binding.parent_product_version_id
            or active.get(binding.product_version_id) != binding.product_key
            or binding.parent_product_version_id not in active
        ):
            raise TimingProductError("rotation_parent_or_overlay_deployment_changed")
        return active[binding.parent_product_version_id]

    def recover_missing(
        self,
        binding: TimingProductBinding,
        calendar: tuple[date, ...],
        parents: tuple[TimingParentRecommendation, ...],
    ) -> None:
        store = ProductTimingStore(self._engine)
        head = store.read(binding.product_version_id)
        if head is None:
            # Bootstrap starts at its first legal live parent; do not invent pre-deployment history.
            return
        configuration = store.configuration(binding.product_version_id)
        schedule = configuration.parent_schedule
        if schedule is None:
            return
        existing = {item.recommendation.decision_session for item in parents}
        missing = tuple(
            day
            for day, following in zip(calendar[:-1], calendar[1:], strict=True)
            if day > head.decision_session
            and day not in existing
            and schedule_period_is_complete(day, next_session=following, schedule_key=schedule)
        )
        if not missing:
            return
        parent_key = self._active_parent_key(binding)
        results = self._parents.run_history(
            parent_key,
            expected_product_version_id=binding.parent_product_version_id,
            decision_sessions=missing,
        )
        if tuple(result.decision_session for result in results) != missing or any(
            result.status != "completed"
            or result.product_key != parent_key
            or result.product_version_id != binding.parent_product_version_id
            or result.product_recommendation_id is None
            for result in results
        ):
            raise TimingProductError("rotation_parent_history_is_incomplete")


def assemble_rotation_timing_service(
    engine: Engine,
    *,
    product_version_ids: tuple[UUID, ...],
    product_root: Path,
    refresh: ProductionCurrentRefreshBoundary,
    run_contexts: RunContextService,
    factors: FactorMaterializationService,
    plan_factory: Callable[
        [ProductTimingConfiguration, ProductionCurrentRefreshResult], RunContextRequest
    ],
    parents: VersionPinnedParentRunner,
) -> ProductTimingService:
    """Restore exact versions and wire dependencies; no refresh, migration or thread starts.

    The candidate environment supplies the anchor-history plan resolver and services.
    They must use its validated release and database; no current defaults are inferred.
    """
    if not product_version_ids or len(set(product_version_ids)) != len(product_version_ids):
        raise TimingProductError("rotation_assembly_versions_are_not_unique")
    evidence = TimingEvidenceStore(product_root / "timing-evidence")
    restored = tuple(
        restore_timing_product_binding(engine, version, evidence_store=evidence)
        for version in product_version_ids
    )
    if len({binding.product_key for binding in restored}) != len(restored):
        raise TimingProductError("rotation_assembly_contains_multiple_versions_of_one_product")
    coordinator = RotationParentCoordinator(engine, parents)
    return ProductTimingService(
        store=ProductTimingStore(engine),
        refresh=refresh,
        source=CanonicalProductionTimingSource(
            run_contexts=run_contexts,
            factors=factors,
            plan_factory=plan_factory,
            parents=SqlTimingParentSource(engine),
            recover_parents=coordinator.recover_missing,
        ),
        bindings={binding.product_key: binding for binding in restored},
        before_run=coordinator,
    )


class ProductTimingScheduler:
    """Starts only when explicitly enabled; each scan uses the same guarded API service."""

    def __init__(
        self,
        service: ProductTimingService,
        *,
        poll_seconds: float = 300,
        require_write: Callable[[], None] | None = None,
    ) -> None:
        if poll_seconds < 1:
            raise ValueError("timing_scheduler_poll_seconds_must_be_positive")
        self._service = service
        self._require_write = require_write
        self._poll_seconds = poll_seconds
        self._stop = Event()
        self._thread: Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        if self._stop.is_set():
            raise RuntimeError("timing_scheduler_is_closed")
        self._thread = Thread(
            target=self._run, name="migratorybird-v025-timing-scheduler", daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            for key in self._service.product_keys():
                if self._stop.is_set():
                    return
                try:
                    if self._require_write is not None:
                        self._require_write()
                    self._service.run_due(key)
                except Exception:
                    # Preserve the last published head; retry on the next poll.
                    continue
            self._stop.wait(self._poll_seconds)
