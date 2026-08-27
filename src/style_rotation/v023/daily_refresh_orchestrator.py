from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from style_rotation.data.refresh.planning import RefreshStage
from style_rotation.v023.daily_refresh_repository import (
    DailyRefreshRepository,
    DataRefreshRunRecord,
)


@dataclass(frozen=True, slots=True)
class DailyRefreshHooks:
    acquire: Callable[[DataRefreshRunRecord], object]
    clean: Callable[[DataRefreshRunRecord, object], object]
    assess_quality: Callable[[DataRefreshRunRecord, object], object]
    publish_gate: Callable[[DataRefreshRunRecord, object, object], object]
    activate: Callable[[DataRefreshRunRecord, object, object], object]
    refresh_products: Callable[[DataRefreshRunRecord, object], object] | None = None


class DailyRefreshOrchestrator:
    """Run one leased generation through the frozen fail-closed stage order."""

    def __init__(
        self,
        repository: DailyRefreshRepository,
        *,
        worker_key: str,
        hooks: DailyRefreshHooks,
    ) -> None:
        if not worker_key.strip():
            raise ValueError("daily refresh worker key is required")
        self._repository = repository
        self._worker_key = worker_key
        self._hooks = hooks

    def run(self, run_id: uuid.UUID) -> DataRefreshRunRecord:
        run = self._repository.claim(run_id, worker_key=self._worker_key)
        try:
            run = self._move(run, RefreshStage.ACQUIRING)
            raw = self._hooks.acquire(run)
            run = self._move(run, RefreshStage.CLEANING)
            canonical = self._hooks.clean(run, raw)
            run = self._move(run, RefreshStage.QUALITY)
            quality = self._hooks.assess_quality(run, canonical)
            run = self._move(run, RefreshStage.GATING)
            gate = self._hooks.publish_gate(run, canonical, quality)
            run = self._move(run, RefreshStage.ACTIVATING)
            activation = self._hooks.activate(run, canonical, gate)
            if self._hooks.refresh_products is not None:
                run = self._move(run, RefreshStage.PRODUCT_REFRESH)
                self._hooks.refresh_products(run, activation)
            return self._move(run, RefreshStage.COMPLETED)
        except Exception as error:
            return self._repository.fail(
                run_id,
                worker_key=self._worker_key,
                error_code=f"{run.status.value}_failed",
                message=str(error) or type(error).__name__,
                details={"error_type": type(error).__name__},
            )

    def _move(
        self, run: DataRefreshRunRecord, stage: RefreshStage
    ) -> DataRefreshRunRecord:
        return self._repository.transition(
            run.run_id,
            worker_key=self._worker_key,
            target=stage,
        )
