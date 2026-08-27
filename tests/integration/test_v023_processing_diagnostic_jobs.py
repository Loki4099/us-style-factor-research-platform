from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import text

from style_rotation.experiment.diagnostics.jobs import ProcessingDiagnosticJobService
from style_rotation.factor.construction_publication import (
    ConstructionSnapshotPublicationService,
)
from style_rotation.lineage.service import ArtifactService
from style_rotation.persistence.database import reset_database
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.workspace.publication import publish_factor_library_and_packs

pytestmark = pytest.mark.integration
DATABASE_URL = os.getenv("STYLE_ROTATION_TEST_DATABASE_URL")


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_processing_diagnostic_job_repository_preserves_retry_root_cause() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)
    publish_factor_library_and_packs(engine)
    snapshot = ConstructionSnapshotPublicationService(engine).publish()
    result = ArtifactService(engine).publish(
        artifact_type="experiment_result",
        artifact_key="diagnostic-job-repository-test",
        version_number=1,
        semantic_payload={"purpose": "diagnostic job repository integration test"},
        content_payload={"status": "published"},
        deterministic_artifact_id=True,
    )
    job_id = uuid.uuid5(uuid.NAMESPACE_URL, "bird:test:processing-diagnostic-job")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO factor.v023_processing_diagnostic_job ("
                "processing_diagnostic_job_id,result_artifact_id,construction_snapshot_id,"
                "definition_id,request_mode,request_fingerprint,status,attempt_number,"
                "requested_at,requested_node_fingerprints) VALUES ("
                ":id,:result,:snapshot,'qlib.v0_9_7.KMID','automatic',:fingerprint,"
                "'queued',1,now(),:nodes)"
            ),
            {
                "id": job_id,
                "result": result.artifact_id,
                "snapshot": snapshot.construction_snapshot_id,
                "fingerprint": "a" * 64,
                "nodes": ["b" * 64],
            },
        )

    jobs = ProcessingDiagnosticJobService(engine)
    claimed = jobs.claim_next(worker_key="diagnostic-integration")
    assert claimed is not None
    assert claimed.job_id == job_id
    assert claimed.status == "running"

    failed = jobs.fail(
        job_id=job_id,
        worker_key="diagnostic-integration",
        error_code="integration_failure",
        message="preserve this first root cause",
    )
    assert failed.status == "failed"
    assert failed.first_root_cause_code == "integration_failure"

    retried = jobs.retry(job_id)
    assert retried.status == "queued"
    assert retried.attempt_number == 2
    assert retried.first_root_cause_code == "integration_failure"

    reclaimed = jobs.claim_next(worker_key="diagnostic-integration-2")
    assert reclaimed is not None and reclaimed.job_id == job_id
    cancelled = jobs.cancel(job_id)
    assert cancelled.status == "cancelled"
    assert cancelled.first_root_cause_code == "integration_failure"
