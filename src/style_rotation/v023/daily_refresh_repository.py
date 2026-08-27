from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.data.refresh.planning import (
    DailyRefreshPlan,
    RefreshScopeSnapshot,
    RefreshStage,
    RefreshStateMachine,
)
from style_rotation.lineage.service import ArtifactService, DependencyInput


@dataclass(frozen=True, slots=True)
class RefreshScopePublication:
    refresh_scope_snapshot_id: uuid.UUID
    artifact_id: uuid.UUID
    scope_fingerprint: str
    reused: bool


@dataclass(frozen=True, slots=True)
class DataRefreshRunRecord:
    run_id: uuid.UUID
    scope_id: uuid.UUID
    target_session: object
    cycle_fingerprint: str
    generation_fingerprint: str
    refresh_mode: str
    generation_ordinal: int
    status: RefreshStage
    lease_owner: str | None
    lease_expires_at: datetime | None
    first_root_cause_code: str | None
    first_root_cause_message: str | None


class DailyRefreshRepository:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish_scope(
        self,
        scope: RefreshScopeSnapshot,
        *,
        dependencies: tuple[DependencyInput, ...] = (),
    ) -> RefreshScopePublication:
        scope_id = uuid.uuid5(
            uuid.NAMESPACE_URL, f"bird:v0.23:refresh-scope:{scope.fingerprint}"
        )
        publication = ArtifactService(self._engine).publish(
            artifact_type="v023_refresh_scope_snapshot",
            artifact_key=f"{scope.dataset_key}:{scope.fingerprint[:16]}",
            version_number=1,
            semantic_payload={
                "dataset_key": scope.dataset_key,
                "scope_fingerprint": scope.fingerprint,
            },
            content_payload=scope.model_dump(mode="json"),
            dependencies=dependencies,
            reason="publish immutable v0.23 daily refresh scope",
            deterministic_artifact_id=True,
            draft_writer=partial(self._write_scope, scope_id=scope_id, scope=scope),
        )
        return RefreshScopePublication(
            refresh_scope_snapshot_id=scope_id,
            artifact_id=publication.artifact_id,
            scope_fingerprint=scope.fingerprint,
            reused=publication.reused,
        )

    def plan_run(
        self,
        plan: DailyRefreshPlan,
        *,
        scope_id: uuid.UUID,
        requested_at: datetime | None = None,
    ) -> DataRefreshRunRecord:
        run_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.23:data-refresh-run:{plan.generation.fingerprint}",
        )
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO ops.v023_data_refresh_run (data_refresh_run_id,"
                    "refresh_scope_snapshot_id,target_session,cycle_fingerprint,"
                    "generation_fingerprint,refresh_mode,generation_ordinal,"
                    "parent_revision_fingerprint,status,requested_at) VALUES ("
                    ":id,:scope,:session,:cycle,:generation,:mode,:ordinal,:parent,"
                    "'planned',:requested) ON CONFLICT (generation_fingerprint) DO NOTHING"
                ),
                {
                    "id": run_id,
                    "scope": scope_id,
                    "session": plan.cycle.target_session,
                    "cycle": plan.cycle.fingerprint,
                    "generation": plan.generation.fingerprint,
                    "mode": plan.generation.refresh_mode,
                    "ordinal": plan.generation.generation_ordinal,
                    "parent": plan.generation.parent_revision_fingerprint,
                    "requested": requested_at or datetime.now(UTC),
                },
            )
        return self.get(run_id)

    def claim(
        self,
        run_id: uuid.UUID,
        *,
        worker_key: str,
        lease_seconds: int = 300,
    ) -> DataRefreshRunRecord:
        if not worker_key.strip() or lease_seconds < 1:
            raise ValueError("refresh worker lease contract is invalid")
        with self._engine.begin() as connection:
            row = connection.execute(
                text(
                    "UPDATE ops.v023_data_refresh_run SET lease_owner=:worker,"
                    "lease_expires_at=now()+make_interval(secs=>:seconds) WHERE "
                    "data_refresh_run_id=:id AND status NOT IN ('completed','failed') AND "
                    "(lease_owner IS NULL OR lease_expires_at<now() OR lease_owner=:worker) "
                    "RETURNING data_refresh_run_id"
                ),
                {"id": run_id, "worker": worker_key, "seconds": lease_seconds},
            ).scalar_one_or_none()
            if row is None:
                raise ValueError("refresh generation is leased by another producer")
        return self.get(run_id)

    def transition(
        self,
        run_id: uuid.UUID,
        *,
        worker_key: str,
        target: RefreshStage,
        details: dict[str, object] | None = None,
    ) -> DataRefreshRunRecord:
        with self._engine.begin() as connection:
            current = connection.execute(
                text(
                    "SELECT status FROM ops.v023_data_refresh_run WHERE "
                    "data_refresh_run_id=:id AND lease_owner=:worker FOR UPDATE"
                ),
                {"id": run_id, "worker": worker_key},
            ).scalar_one_or_none()
            if current is None:
                raise ValueError("refresh transition requires the active lease")
            RefreshStateMachine.transition(RefreshStage(str(current)), target)
            terminal = target in {RefreshStage.COMPLETED, RefreshStage.FAILED}
            connection.execute(
                text(
                    "UPDATE ops.v023_data_refresh_run SET status=:status,"
                    "published_at=CASE WHEN :completed THEN now() ELSE published_at END,"
                    "lease_owner=CASE WHEN :terminal THEN NULL ELSE lease_owner END,"
                    "lease_expires_at=CASE WHEN :terminal THEN NULL ELSE lease_expires_at END "
                    "WHERE data_refresh_run_id=:id"
                ),
                {
                    "id": run_id,
                    "status": target.value,
                    "completed": target is RefreshStage.COMPLETED,
                    "terminal": terminal,
                },
            )
            sequence = connection.scalar(
                text(
                    "SELECT COALESCE(max(sequence_number),0)+1 FROM "
                    "ops.v023_data_refresh_event WHERE data_refresh_run_id=:id"
                ),
                {"id": run_id},
            )
            connection.execute(
                text(
                    "INSERT INTO ops.v023_data_refresh_event (data_refresh_event_id,"
                    "data_refresh_run_id,sequence_number,stage,event_type,severity,details,"
                    "occurred_at) VALUES (:event,:run,:sequence,:stage,'stage_transition',"
                    "'info',CAST(:details AS jsonb),now())"
                ),
                {
                    "event": uuid.uuid4(),
                    "run": run_id,
                    "sequence": sequence,
                    "stage": target.value,
                    "details": json.dumps(details or {}, ensure_ascii=False),
                },
            )
        return self.get(run_id)

    def get(self, run_id: uuid.UUID) -> DataRefreshRunRecord:
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT * FROM ops.v023_data_refresh_run WHERE data_refresh_run_id=:id"
                ),
                {"id": run_id},
            ).mappings().one_or_none()
        if row is None:
            raise LookupError(f"data refresh run was not found: {run_id}")
        return DataRefreshRunRecord(
            run_id=row["data_refresh_run_id"],
            scope_id=row["refresh_scope_snapshot_id"],
            target_session=row["target_session"],
            cycle_fingerprint=row["cycle_fingerprint"],
            generation_fingerprint=row["generation_fingerprint"],
            refresh_mode=row["refresh_mode"],
            generation_ordinal=row["generation_ordinal"],
            status=RefreshStage(row["status"]),
            lease_owner=row["lease_owner"],
            lease_expires_at=row["lease_expires_at"],
            first_root_cause_code=row["first_root_cause_code"],
            first_root_cause_message=row["first_root_cause_message"],
        )

    def record_activation(
        self,
        run_id: uuid.UUID,
        *,
        worker_key: str,
        activation_id: uuid.UUID,
    ) -> None:
        with self._engine.begin() as connection:
            updated = connection.execute(
                text(
                    "UPDATE ops.v023_data_refresh_run SET activation_event_id=:activation "
                    "WHERE data_refresh_run_id=:run AND lease_owner=:worker AND "
                    "status='activating' RETURNING data_refresh_run_id"
                ),
                {"activation": activation_id, "run": run_id, "worker": worker_key},
            ).scalar_one_or_none()
        if updated is None:
            raise ValueError("recording activation requires the active refresh lease")

    def fail(
        self,
        run_id: uuid.UUID,
        *,
        worker_key: str,
        error_code: str,
        message: str,
        details: dict[str, object] | None = None,
    ) -> DataRefreshRunRecord:
        if not error_code.strip() or not message.strip():
            raise ValueError("refresh failure requires a stable code and message")
        with self._engine.begin() as connection:
            row = connection.execute(
                text(
                    "UPDATE ops.v023_data_refresh_run SET status='failed',"
                    "first_root_cause_code=COALESCE(first_root_cause_code,:code),"
                    "first_root_cause_message=COALESCE(first_root_cause_message,:message),"
                    "lease_owner=NULL,lease_expires_at=NULL WHERE data_refresh_run_id=:id "
                    "AND lease_owner=:worker AND status NOT IN ('completed','failed') "
                    "RETURNING data_refresh_run_id"
                ),
                {
                    "id": run_id,
                    "worker": worker_key,
                    "code": error_code.strip(),
                    "message": message[:4000],
                },
            ).scalar_one_or_none()
            if row is None:
                raise ValueError("refresh failure requires the active lease")
            sequence = connection.scalar(
                text(
                    "SELECT COALESCE(max(sequence_number),0)+1 FROM "
                    "ops.v023_data_refresh_event WHERE data_refresh_run_id=:id"
                ),
                {"id": run_id},
            )
            connection.execute(
                text(
                    "INSERT INTO ops.v023_data_refresh_event (data_refresh_event_id,"
                    "data_refresh_run_id,sequence_number,stage,event_type,severity,details,"
                    "occurred_at) VALUES (:event,:run,:sequence,'failed','first_root_cause',"
                    "'error',CAST(:details AS jsonb),now())"
                ),
                {
                    "event": uuid.uuid4(),
                    "run": run_id,
                    "sequence": sequence,
                    "details": json.dumps(
                        {
                            "error_code": error_code.strip(),
                            "message": message[:4000],
                            **(details or {}),
                        },
                        ensure_ascii=False,
                    ),
                },
            )
        return self.get(run_id)

    @staticmethod
    def _write_scope(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        scope_id: uuid.UUID,
        scope: RefreshScopeSnapshot,
    ) -> None:
        connection.execute(
            text(
                "INSERT INTO data.v023_refresh_scope_snapshot ("
                "refresh_scope_snapshot_id,artifact_id,dataset_key,scope_fingerprint,"
                "snapshot_document) VALUES (:id,:artifact,:dataset,:fingerprint,"
                "CAST(:document AS jsonb))"
            ),
            {
                "id": scope_id,
                "artifact": artifact_id,
                "dataset": scope.dataset_key,
                "fingerprint": scope.fingerprint,
                "document": scope.model_dump_json(),
            },
        )
