from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Literal, cast

from sqlalchemy import Engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.v023.construction_index import construction_entry
from style_rotation.v023.factor_library_api import FactorConstructionGraph
from style_rotation.v023.processing_diagnostic_contracts import (
    DiagnosticAvailability,
    DiagnosticJobState,
    load_processing_diagnostic_policy,
)


@dataclass(frozen=True, slots=True)
class ProcessingDiagnosticJobRecord:
    job_id: uuid.UUID
    result_artifact_id: uuid.UUID
    construction_snapshot_id: uuid.UUID
    definition_id: str
    request_mode: Literal["automatic", "full_path"]
    request_fingerprint: str
    status: DiagnosticJobState
    attempt_number: int
    requested_node_fingerprints: tuple[str, ...]
    requested_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    first_root_cause_code: str | None
    first_root_cause_message: str | None

    def to_document(self) -> dict[str, object]:
        document = asdict(self)
        document["job_id"] = str(self.job_id)
        document["result_artifact_id"] = str(self.result_artifact_id)
        document["construction_snapshot_id"] = str(self.construction_snapshot_id)
        for key in ("requested_at", "started_at", "completed_at"):
            value = document[key]
            document[key] = value.isoformat() if isinstance(value, datetime) else None
        return document


class ProcessingDiagnosticJobService:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def enqueue(
        self,
        *,
        result_artifact_id: uuid.UUID,
        definition_id: str,
        mode: Literal["automatic", "full_path"],
        expected_construction_fingerprint: str | None = None,
    ) -> ProcessingDiagnosticJobRecord:
        entry = construction_entry(definition_id)
        policy = load_processing_diagnostic_policy()
        with self._engine.connect() as connection:
            snapshot = connection.execute(
                text(
                    "SELECT construction_snapshot_id,checkpoint_policy_fingerprint,"
                    "snapshot_document FROM factor.v023_construction_snapshot "
                    "ORDER BY created_at DESC LIMIT 1"
                )
            ).mappings().one_or_none()
        if snapshot is None:
            raise LookupError("matching published construction snapshot was not found")
        snapshot_document = snapshot["snapshot_document"]
        if not isinstance(snapshot_document, dict):
            raise LookupError("published construction snapshot is malformed")
        graphs = snapshot_document.get("graphs")
        frozen_graph = graphs.get(definition_id) if isinstance(graphs, dict) else None
        if frozen_graph is None:
            raise LookupError("factor is absent from the published construction snapshot")
        graph = FactorConstructionGraph.model_validate(frozen_graph)
        snapshot_matches = (
            graph.graph_fingerprint == entry.graph.graph_fingerprint
            and snapshot["checkpoint_policy_fingerprint"] == policy.fingerprint
        )
        if not snapshot_matches:
            raise LookupError("matching published construction snapshot was not found")
        if (
            expected_construction_fingerprint is not None
            and expected_construction_fingerprint != graph.graph_fingerprint
        ):
            raise ValueError("factor construction changed; refresh before requesting diagnostics")
        eligible = tuple(
            node.node_fingerprint
            for node in graph.nodes
            if node.diagnostic_eligible and node.meaningful
        )
        terminal = tuple(
            node.node_fingerprint
            for node in graph.nodes
            if "stored_terminal" in node.root_roles and node.diagnostic_eligible
        )
        if mode == "automatic":
            intermediate = tuple(node for node in eligible if node not in terminal)
            node_limit = policy.automatic_probe_budget.maximum_intermediate_nodes
            selected = (*terminal, *intermediate[:node_limit])
        else:
            selected = eligible
        if not selected:
            raise ValueError("factor construction contains no diagnostic-eligible nodes")
        with self._engine.begin() as connection:
            result_row = connection.execute(
                text(
                    "SELECT artifact.status,graph.normalized_graph FROM lineage.artifact "
                    "artifact JOIN experiment.v022_portfolio_cell_runtime_result result "
                    "ON result.artifact_id=artifact.artifact_id JOIN "
                    "experiment.v022_portfolio_cell_work_spec spec ON "
                    "spec.graph_work_item_id=result.graph_work_item_id JOIN "
                    "experiment.v022_suite_runtime_plan plan ON "
                    "plan.suite_runtime_plan_id=spec.suite_runtime_plan_id JOIN "
                    "workspace.compiled_research_graph graph ON "
                    "graph.compiled_research_graph_id=plan.compiled_research_graph_id "
                    "WHERE artifact.artifact_id=:result AND artifact.artifact_type IN ("
                    "'experiment_result','v022_portfolio_cell_runtime_result')"
                ),
                {"result": result_artifact_id},
            ).mappings().one_or_none()
            if result_row is None or result_row["status"] != "published":
                raise LookupError("published experiment Result was not found")
            if definition_id not in _selected_definition_ids(result_row["normalized_graph"]):
                raise ValueError("factor was not selected by this experiment Result")
            request_fingerprint = sha256_hexdigest(
                {
                    "contract": "v0.23.processing_diagnostic_job_request.v1",
                    "result_artifact_id": str(result_artifact_id),
                    "construction_snapshot_id": str(snapshot["construction_snapshot_id"]),
                    "definition_id": definition_id,
                    "mode": mode,
                    "node_fingerprints": selected,
                    "policy_fingerprint": policy.fingerprint,
                }
            )
            job_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"bird:v0.23:processing-diagnostic-job:{request_fingerprint}",
            )
            now = datetime.now(UTC)
            connection.execute(
                text(
                    "INSERT INTO factor.v023_processing_diagnostic_job ("
                    "processing_diagnostic_job_id,result_artifact_id,construction_snapshot_id,"
                    "definition_id,request_mode,request_fingerprint,status,attempt_number,"
                    "requested_at,requested_node_fingerprints) VALUES ("
                    ":id,:result,:snapshot,:definition,:mode,:fingerprint,'queued',1,:now,:nodes) "
                    "ON CONFLICT (request_fingerprint) DO NOTHING"
                ),
                {
                    "id": job_id,
                    "result": result_artifact_id,
                    "snapshot": snapshot["construction_snapshot_id"],
                    "definition": definition_id,
                    "mode": mode,
                    "fingerprint": request_fingerprint,
                    "now": now,
                    "nodes": list(selected),
                },
            )
        return self.get(job_id)

    def enqueue_automatic_for_suite(
        self, research_suite_id: uuid.UUID
    ) -> tuple[ProcessingDiagnosticJobRecord, ...]:
        """Idempotently enqueue sidecars for every published result/selected Factor."""
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT graph.normalized_graph FROM experiment.v022_research_suite suite "
                    "JOIN workspace.compiled_research_graph graph ON "
                    "graph.compiled_research_graph_id=suite.compiled_research_graph_id "
                    "WHERE suite.research_suite_id=:suite"
                ),
                {"suite": research_suite_id},
            ).mappings().one_or_none()
            result_ids = tuple(
                connection.scalars(
                    text(
                        "SELECT DISTINCT result.artifact_id FROM "
                        "experiment.v022_research_suite_graph_run_binding binding "
                        "JOIN experiment.v022_suite_runtime_plan plan ON "
                        "plan.graph_run_id=binding.graph_run_id "
                        "JOIN experiment.v022_portfolio_cell_work_spec spec ON "
                        "spec.suite_runtime_plan_id=plan.suite_runtime_plan_id "
                        "JOIN experiment.v022_portfolio_cell_runtime_result result ON "
                        "result.graph_work_item_id=spec.graph_work_item_id "
                        "JOIN lineage.artifact artifact ON artifact.artifact_id=result.artifact_id "
                        "AND artifact.status='published' WHERE binding.research_suite_id=:suite "
                        "ORDER BY result.artifact_id"
                    ),
                    {"suite": research_suite_id},
                )
            )
        if row is None:
            raise LookupError(f"research Suite was not found: {research_suite_id}")
        definition_ids = _selected_definition_ids(row["normalized_graph"])
        jobs: list[ProcessingDiagnosticJobRecord] = []
        for result_id in result_ids:
            for definition_id in definition_ids:
                jobs.append(
                    self.enqueue(
                        result_artifact_id=cast(uuid.UUID, result_id),
                        definition_id=definition_id,
                        mode="automatic",
                    )
                )
        return tuple(jobs)

    def get(self, job_id: uuid.UUID) -> ProcessingDiagnosticJobRecord:
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT * FROM factor.v023_processing_diagnostic_job "
                    "WHERE processing_diagnostic_job_id=:id"
                ),
                {"id": job_id},
            ).mappings().one_or_none()
        if row is None:
            raise LookupError(f"processing diagnostic job was not found: {job_id}")
        return _job_record(dict(row))

    def claim_next(
        self, *, worker_key: str, lease_seconds: int = 300
    ) -> ProcessingDiagnosticJobRecord | None:
        if not worker_key.strip() or lease_seconds < 1:
            raise ValueError("diagnostic worker lease contract is invalid")
        with self._engine.begin() as connection:
            row = connection.execute(
                text(
                    "SELECT processing_diagnostic_job_id FROM "
                    "factor.v023_processing_diagnostic_job WHERE status='queued' OR "
                    "(status='running' AND lease_expires_at < now()) "
                    "ORDER BY requested_at FOR UPDATE SKIP LOCKED LIMIT 1"
                )
            ).mappings().one_or_none()
            if row is None:
                return None
            job_id = row["processing_diagnostic_job_id"]
            claimed = connection.execute(
                text(
                    "UPDATE factor.v023_processing_diagnostic_job SET status='running',"
                    "lease_owner=:worker,lease_expires_at=now()+make_interval(secs=>:seconds),"
                    "started_at=COALESCE(started_at,now()) WHERE "
                    "processing_diagnostic_job_id=:id RETURNING *"
                ),
                {"id": job_id, "worker": worker_key, "seconds": lease_seconds},
            ).mappings().one()
        return _job_record(dict(claimed))

    def complete(self, *, job_id: uuid.UUID, worker_key: str) -> ProcessingDiagnosticJobRecord:
        with self._engine.begin() as connection:
            diagnostic_exists = connection.scalar(
                text(
                    "SELECT EXISTS (SELECT 1 FROM factor.v023_processing_diagnostic_set "
                    "WHERE processing_diagnostic_job_id=:id)"
                ),
                {"id": job_id},
            )
            if not diagnostic_exists:
                raise ValueError("diagnostic job cannot complete before publication")
            updated = connection.execute(
                text(
                    "UPDATE factor.v023_processing_diagnostic_job SET status='completed',"
                    "completed_at=now(),lease_owner=NULL,lease_expires_at=NULL WHERE "
                    "processing_diagnostic_job_id=:id AND status='running' AND "
                    "lease_owner=:worker RETURNING processing_diagnostic_job_id"
                ),
                {"id": job_id, "worker": worker_key},
            ).scalar_one_or_none()
            if updated is None:
                raise ValueError("diagnostic job lease is not owned by this worker")
        return self.get(job_id)

    def fail(
        self,
        *,
        job_id: uuid.UUID,
        worker_key: str,
        error_code: str,
        message: str,
    ) -> ProcessingDiagnosticJobRecord:
        if not error_code.strip() or not message.strip():
            raise ValueError("diagnostic failure requires a stable code and message")
        with self._engine.begin() as connection:
            updated = connection.execute(
                text(
                    "UPDATE factor.v023_processing_diagnostic_job SET status='failed',"
                    "completed_at=now(),lease_owner=NULL,lease_expires_at=NULL,"
                    "first_root_cause_code=COALESCE(first_root_cause_code,:code),"
                    "first_root_cause_message=COALESCE(first_root_cause_message,:message) "
                    "WHERE processing_diagnostic_job_id=:id AND status='running' AND "
                    "lease_owner=:worker RETURNING processing_diagnostic_job_id"
                ),
                {
                    "id": job_id,
                    "worker": worker_key,
                    "code": error_code,
                    "message": message[:4000],
                },
            ).scalar_one_or_none()
            if updated is None:
                raise ValueError("diagnostic job lease is not owned by this worker")
        return self.get(job_id)

    def retry(self, job_id: uuid.UUID) -> ProcessingDiagnosticJobRecord:
        """Retry one failed/cancelled sidecar while preserving its first root cause."""

        with self._engine.begin() as connection:
            updated = connection.scalar(
                text(
                    "UPDATE factor.v023_processing_diagnostic_job SET status='queued',"
                    "attempt_number=attempt_number+1,requested_at=now(),started_at=NULL,"
                    "completed_at=NULL,lease_owner=NULL,lease_expires_at=NULL WHERE "
                    "processing_diagnostic_job_id=:id AND status IN ('failed','cancelled') "
                    "RETURNING processing_diagnostic_job_id"
                ),
                {"id": job_id},
            )
        if updated is None:
            raise ValueError("only failed or cancelled diagnostics can be retried")
        return self.get(job_id)

    def cancel(self, job_id: uuid.UUID) -> ProcessingDiagnosticJobRecord:
        """Cancel queued/running diagnostics without mutating the experiment Result."""

        with self._engine.begin() as connection:
            updated = connection.scalar(
                text(
                    "UPDATE factor.v023_processing_diagnostic_job SET status='cancelled',"
                    "completed_at=now(),lease_owner=NULL,lease_expires_at=NULL WHERE "
                    "processing_diagnostic_job_id=:id AND status IN ('queued','running') "
                    "RETURNING processing_diagnostic_job_id"
                ),
                {"id": job_id},
            )
        if updated is None:
            raise ValueError("only queued or running diagnostics can be cancelled")
        return self.get(job_id)

    def availability(
        self, *, result_artifact_id: uuid.UUID, definition_id: str
    ) -> dict[str, object]:
        with self._engine.connect() as connection:
            published = connection.execute(
                text(
                    "SELECT diagnostic.processing_diagnostic_set_id,"
                    "diagnostic.availability,diagnostic.artifact_id,"
                    "diagnostic.diagnostic_fingerprint,diagnostic.metric_engine_version,"
                    "diagnostic.coverage_start,diagnostic.coverage_end,"
                    "diagnostic.periodic_payload_manifest "
                    "FROM factor.v023_processing_diagnostic_set diagnostic "
                    "WHERE diagnostic.result_artifact_id=:result AND "
                    "diagnostic.definition_id=:definition "
                    "ORDER BY diagnostic.created_at DESC LIMIT 1"
                ),
                {"result": result_artifact_id, "definition": definition_id},
            ).mappings().one_or_none()
            job = connection.execute(
                text(
                    "SELECT * FROM factor.v023_processing_diagnostic_job WHERE "
                    "result_artifact_id=:result AND definition_id=:definition "
                    "ORDER BY requested_at DESC LIMIT 1"
                ),
                {"result": result_artifact_id, "definition": definition_id},
            ).mappings().one_or_none()
            summaries: list[dict[str, object]] = []
            edges: list[dict[str, object]] = []
            if published is not None:
                summaries = [
                    dict(row)
                    for row in connection.execute(
                        text(
                            "SELECT semantic_node_fingerprint,metric_family,eligible,"
                            "reason_code,expected_count,observed_count,coverage_ratio,"
                            "summary_document FROM "
                            "factor.v023_processing_node_diagnostic_summary WHERE "
                            "processing_diagnostic_set_id=:id ORDER BY "
                            "semantic_node_fingerprint"
                        ),
                        {"id": published["processing_diagnostic_set_id"]},
                    ).mappings()
                ]
                edges = [
                    dict(row)
                    for row in connection.execute(
                        text(
                            "SELECT parent_fingerprint,child_fingerprint,ordinal,"
                            "diagnostic_document FROM "
                            "factor.v023_processing_edge_diagnostic WHERE "
                            "processing_diagnostic_set_id=:id ORDER BY ordinal"
                        ),
                        {"id": published["processing_diagnostic_set_id"]},
                    ).mappings()
                ]
        if published is not None:
            availability: DiagnosticAvailability = cast(
                DiagnosticAvailability, published["availability"]
            )
            return {
                "availability": availability,
                "diagnostic": {
                    **dict(published),
                    "node_summaries": summaries,
                    "edge_diagnostics": edges,
                    "edge_interpretation": "descriptive_change_not_causal_contribution",
                },
                "job": _job_record(dict(job)).to_document() if job is not None else None,
            }
        if job is None:
            return {"availability": "not_requested", "diagnostic": None, "job": None}
        record = _job_record(dict(job))
        mapped: DiagnosticAvailability = cast(
            DiagnosticAvailability,
            {
                "queued": "queued",
                "running": "running",
                "completed": "failed",
                "failed": "failed",
                "cancelled": "cancelled",
            }[record.status],
        )
        return {"availability": mapped, "diagnostic": None, "job": record.to_document()}


def _job_record(row: dict[str, object]) -> ProcessingDiagnosticJobRecord:
    return ProcessingDiagnosticJobRecord(
        job_id=cast(uuid.UUID, row["processing_diagnostic_job_id"]),
        result_artifact_id=cast(uuid.UUID, row["result_artifact_id"]),
        construction_snapshot_id=cast(uuid.UUID, row["construction_snapshot_id"]),
        definition_id=str(row["definition_id"]),
        request_mode=cast(Literal["automatic", "full_path"], row["request_mode"]),
        request_fingerprint=str(row["request_fingerprint"]),
        status=cast(DiagnosticJobState, row["status"]),
        attempt_number=int(cast(int, row["attempt_number"])),
        requested_node_fingerprints=tuple(cast(list[str], row["requested_node_fingerprints"])),
        requested_at=cast(datetime, row["requested_at"]),
        started_at=cast(datetime | None, row.get("started_at")),
        completed_at=cast(datetime | None, row.get("completed_at")),
        first_root_cause_code=cast(str | None, row.get("first_root_cause_code")),
        first_root_cause_message=cast(str | None, row.get("first_root_cause_message")),
    )


def _selected_definition_ids(normalized_graph: object) -> tuple[str, ...]:
    if not isinstance(normalized_graph, dict):
        return ()
    selection = normalized_graph.get("v023_feature_selection")
    if not isinstance(selection, dict):
        return ()
    raw = selection.get("ordered_definition_ids")
    if not isinstance(raw, list | tuple):
        return ()
    definition_ids = tuple(item for item in raw if isinstance(item, str) and item)
    if len(definition_ids) != len(raw) or len(set(definition_ids)) != len(definition_ids):
        raise ValueError("Suite has an invalid v0.23 Factor selection")
    return definition_ids


DiagnosticProcessor = Callable[[ProcessingDiagnosticJobRecord], None]


class ProcessingDiagnosticWorker:
    """One-concurrency sidecar worker; a failure never mutates the experiment Result."""

    def __init__(
        self,
        jobs: ProcessingDiagnosticJobService,
        *,
        worker_key: str,
        processor: DiagnosticProcessor,
    ) -> None:
        self._jobs = jobs
        self._worker_key = worker_key
        self._processor = processor

    def run_once(self) -> ProcessingDiagnosticJobRecord | None:
        job = self._jobs.claim_next(worker_key=self._worker_key)
        if job is None:
            return None
        try:
            self._processor(job)
            return self._jobs.complete(job_id=job.job_id, worker_key=self._worker_key)
        except Exception as error:
            return self._jobs.fail(
                job_id=job.job_id,
                worker_key=self._worker_key,
                error_code="processing_diagnostic_worker_failed",
                message=str(error) or type(error).__name__,
            )
