from __future__ import annotations

import uuid
from dataclasses import replace

from style_rotation.data.refresh.planning import RefreshStage
from style_rotation.v023.daily_refresh_orchestrator import (
    DailyRefreshHooks,
    DailyRefreshOrchestrator,
)
from style_rotation.v023.daily_refresh_repository import DataRefreshRunRecord


def _record(status: RefreshStage = RefreshStage.PLANNED) -> DataRefreshRunRecord:
    return DataRefreshRunRecord(
        run_id=uuid.uuid4(),
        scope_id=uuid.uuid4(),
        target_session="2026-08-25",
        cycle_fingerprint="a" * 64,
        generation_fingerprint="b" * 64,
        refresh_mode="normal",
        generation_ordinal=1,
        status=status,
        lease_owner="worker",
        lease_expires_at=None,
        first_root_cause_code=None,
        first_root_cause_message=None,
    )


class _Repository:
    def __init__(self) -> None:
        self.record = _record()
        self.stages: list[RefreshStage] = []

    def claim(self, run_id: uuid.UUID, *, worker_key: str) -> DataRefreshRunRecord:
        assert run_id == self.record.run_id and worker_key == "worker"
        return self.record

    def transition(
        self,
        run_id: uuid.UUID,
        *,
        worker_key: str,
        target: RefreshStage,
    ) -> DataRefreshRunRecord:
        assert run_id == self.record.run_id and worker_key == "worker"
        self.stages.append(target)
        self.record = replace(self.record, status=target)
        return self.record

    def fail(
        self,
        run_id: uuid.UUID,
        *,
        worker_key: str,
        error_code: str,
        message: str,
        details: dict[str, object] | None = None,
    ) -> DataRefreshRunRecord:
        del run_id, worker_key, details
        self.record = replace(
            self.record,
            status=RefreshStage.FAILED,
            first_root_cause_code=error_code,
            first_root_cause_message=message,
        )
        return self.record


def test_orchestrator_runs_exact_stage_order() -> None:
    repository = _Repository()
    calls: list[str] = []
    hooks = DailyRefreshHooks(
        acquire=lambda _: calls.append("acquire") or "raw",
        clean=lambda _, raw: calls.append(f"clean:{raw}") or "canonical",
        assess_quality=lambda _, canonical: calls.append(f"quality:{canonical}")
        or "quality",
        publish_gate=lambda _, canonical, quality: calls.append(
            f"gate:{canonical}:{quality}"
        )
        or "gate",
        activate=lambda _, canonical, gate: calls.append(
            f"activate:{canonical}:{gate}"
        )
        or "activation",
        refresh_products=lambda _, activation: calls.append(
            f"products:{activation}"
        ),
    )

    result = DailyRefreshOrchestrator(
        repository, worker_key="worker", hooks=hooks  # type: ignore[arg-type]
    ).run(repository.record.run_id)

    assert result.status is RefreshStage.COMPLETED
    assert repository.stages == [
        RefreshStage.ACQUIRING,
        RefreshStage.CLEANING,
        RefreshStage.QUALITY,
        RefreshStage.GATING,
        RefreshStage.ACTIVATING,
        RefreshStage.PRODUCT_REFRESH,
        RefreshStage.COMPLETED,
    ]
    assert calls[-1] == "products:activation"


def test_orchestrator_preserves_first_stage_failure() -> None:
    repository = _Repository()
    hooks = DailyRefreshHooks(
        acquire=lambda _: (_ for _ in ()).throw(RuntimeError("provider unavailable")),
        clean=lambda _, raw: raw,
        assess_quality=lambda _, canonical: canonical,
        publish_gate=lambda _, canonical, quality: quality,
        activate=lambda _, canonical, gate: gate,
    )

    result = DailyRefreshOrchestrator(
        repository, worker_key="worker", hooks=hooks  # type: ignore[arg-type]
    ).run(repository.record.run_id)

    assert result.status is RefreshStage.FAILED
    assert result.first_root_cause_code == "acquiring_failed"
    assert result.first_root_cause_message == "provider unavailable"
