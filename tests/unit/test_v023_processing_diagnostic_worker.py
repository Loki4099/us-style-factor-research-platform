from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from style_rotation.v023.processing_diagnostic_jobs import (
    ProcessingDiagnosticJobRecord,
    ProcessingDiagnosticWorker,
    _selected_definition_ids,
)


def _job(status: str = "running") -> ProcessingDiagnosticJobRecord:
    return ProcessingDiagnosticJobRecord(
        job_id=uuid.UUID(int=1),
        result_artifact_id=uuid.UUID(int=2),
        construction_snapshot_id=uuid.UUID(int=3),
        definition_id="qlib.v0_9_7.KMID",
        request_mode="full_path",
        request_fingerprint="a" * 64,
        status=status,  # type: ignore[arg-type]
        attempt_number=1,
        requested_node_fingerprints=("b" * 64,),
        requested_at=datetime(2026, 8, 26, tzinfo=UTC),
        started_at=datetime(2026, 8, 26, tzinfo=UTC),
        completed_at=None,
        first_root_cause_code=None,
        first_root_cause_message=None,
    )


class _Jobs:
    def __init__(self) -> None:
        self.failed = False
        self.completed = False

    def claim_next(self, *, worker_key: str):  # type: ignore[no-untyped-def]
        del worker_key
        return _job()

    def complete(self, *, job_id, worker_key):  # type: ignore[no-untyped-def]
        del job_id, worker_key
        self.completed = True
        return _job("completed")

    def fail(self, **kwargs):  # type: ignore[no-untyped-def]
        assert kwargs["error_code"] == "processing_diagnostic_worker_failed"
        self.failed = True
        return _job("failed")


def test_diagnostic_worker_failure_is_captured_by_sidecar_job() -> None:
    jobs = _Jobs()

    result = ProcessingDiagnosticWorker(
        jobs,  # type: ignore[arg-type]
        worker_key="diagnostic-1",
        processor=lambda job: (_ for _ in ()).throw(RuntimeError("probe broke")),
    ).run_once()

    assert result is not None and result.status == "failed"
    assert jobs.failed is True
    assert jobs.completed is False


def test_diagnostic_worker_completes_after_processor_publication() -> None:
    jobs = _Jobs()
    processed: list[uuid.UUID] = []

    result = ProcessingDiagnosticWorker(
        jobs,  # type: ignore[arg-type]
        worker_key="diagnostic-1",
        processor=lambda job: processed.append(job.job_id),
    ).run_once()

    assert result is not None and result.status == "completed"
    assert processed == [uuid.UUID(int=1)]
    assert jobs.completed is True


def test_selected_definition_ids_are_read_from_frozen_graph() -> None:
    assert _selected_definition_ids(
        {
            "v023_feature_selection": {
                "ordered_definition_ids": ["qlib.alpha001", "price.momentum_12_1"]
            }
        }
    ) == ("qlib.alpha001", "price.momentum_12_1")
    assert _selected_definition_ids({}) == ()

    with pytest.raises(ValueError, match="invalid"):
        _selected_definition_ids(
            {"v023_feature_selection": {"ordered_definition_ids": ["same", "same"]}}
        )
