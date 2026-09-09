"""Transactional operational records for the v0.24 production refresh lane."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from sqlalchemy import Engine, and_, insert, select, update
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.production import ProductionRefreshPlan
from style_rotation.persistence.v024_schema import V024_METADATA

_ARTIFACT = V024_METADATA.tables["lineage.artifact"]
_RUN = V024_METADATA.tables["ops.data_refresh_run"]
_ATTEMPT = V024_METADATA.tables["ops.data_refresh_subject_attempt"]
_IDENTIFIER = V024_METADATA.tables["catalog.identifier_interval"]

RunStatus = Literal["planned", "running", "completed", "failed", "cancelled"]
AttemptStatus = Literal["running", "completed", "failed", "skipped"]


@dataclass(frozen=True, slots=True)
class ProductionRefreshRun:
    run_id: uuid.UUID
    plan_artifact_id: uuid.UUID
    status: RunStatus
    plan_fingerprint: str
    lease_owner: str | None
    fencing_token: int


class V024ProductionRefreshRepository:
    """Record one idempotent refresh and every per-Listing attempt.

    The operational tables are mutable by design; all Dataset, evidence and
    release records remain immutable.  Fencing tokens prevent an expired worker
    from completing a run after a replacement worker has claimed it.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def plan(
        self,
        plan: ProductionRefreshPlan,
        *,
        requested_at: datetime | None = None,
    ) -> ProductionRefreshRun:
        timestamp = requested_at or datetime.now(UTC)
        if timestamp.tzinfo is None:
            raise ValueError("production refresh requested_at must be timezone-aware")
        run_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:production-refresh-run:{plan.fingerprint}",
        )
        plan_artifact_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:artifact:production-refresh-plan:{plan.fingerprint}",
        )
        with self._engine.begin() as connection:
            if (
                connection.scalar(
                    select(_ARTIFACT.c.artifact_id).where(
                        _ARTIFACT.c.artifact_id == plan_artifact_id
                    )
                )
                is None
            ):
                connection.execute(
                    insert(_ARTIFACT).values(
                        artifact_id=plan_artifact_id,
                        artifact_type="production_refresh_plan",
                        artifact_key=f"{plan.activation_channel}:{plan.target_session}",
                        semantic_fingerprint=plan.fingerprint,
                        content_hash=plan.fingerprint,
                        storage_uri=None,
                        metadata_document=plan.model_dump(mode="json"),
                        published_at=timestamp,
                    )
                )
            if (
                connection.scalar(
                    select(_RUN.c.data_refresh_run_id).where(
                        _RUN.c.data_refresh_run_id == run_id
                    )
                )
                is None
            ):
                connection.execute(
                    insert(_RUN).values(
                        data_refresh_run_id=run_id,
                        usage_profile="production_current",
                        status="planned",
                        requested_at=timestamp,
                        started_at=None,
                        finished_at=None,
                        knowledge_cutoff_at=plan.knowledge_cutoff_at,
                        plan_fingerprint=plan.fingerprint,
                        lease_owner=None,
                        lease_expires_at=None,
                        fencing_token=0,
                        summary_document={
                            "lane": plan.lane,
                            "activation_channel": plan.activation_channel,
                            "target_session": plan.target_session.isoformat(),
                            "plan_artifact_id": str(plan_artifact_id),
                            "subject_count": len(plan.subjects),
                        },
                    )
                )
        return self.get(run_id)

    def claim(
        self,
        run_id: uuid.UUID,
        *,
        worker_key: str,
        lease_seconds: int = 300,
        now: datetime | None = None,
    ) -> ProductionRefreshRun:
        timestamp = now or datetime.now(UTC)
        if not worker_key.strip() or lease_seconds < 1 or timestamp.tzinfo is None:
            raise ValueError("production refresh lease is invalid")
        with self._engine.begin() as connection:
            current = (
                connection.execute(
                    select(_RUN).where(_RUN.c.data_refresh_run_id == run_id).with_for_update()
                )
                .mappings()
                .one_or_none()
            )
            if current is None:
                raise LookupError(f"production refresh run was not found: {run_id}")
            if current["status"] in {"completed", "failed", "cancelled"}:
                raise ValueError("terminal production refresh run cannot be claimed")
            lease_expired = (
                current["lease_expires_at"] is None
                or current["lease_expires_at"] <= timestamp
            )
            if current["lease_owner"] not in {None, worker_key} and not lease_expired:
                raise ValueError("production refresh run is leased by another worker")
            fencing_token = int(current["fencing_token"]) + 1
            connection.execute(
                update(_RUN)
                .where(_RUN.c.data_refresh_run_id == run_id)
                .values(
                    status="running",
                    started_at=current["started_at"] or timestamp,
                    lease_owner=worker_key,
                    lease_expires_at=timestamp + timedelta(seconds=lease_seconds),
                    fencing_token=fencing_token,
                )
            )
        return self.get(run_id)

    def start_subject(
        self,
        run: ProductionRefreshRun,
        *,
        subject_key: str,
        provider_key: str,
        attempt_number: int = 1,
        started_at: datetime | None = None,
    ) -> uuid.UUID:
        timestamp = started_at or datetime.now(UTC)
        if attempt_number < 1 or timestamp.tzinfo is None:
            raise ValueError("production refresh subject attempt is invalid")
        attempt_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:refresh-attempt:{run.run_id}:{subject_key}:{attempt_number}",
        )
        with self._engine.begin() as connection:
            self._require_fence(connection, run)
            existing = connection.scalar(
                select(_ATTEMPT.c.data_refresh_subject_attempt_id).where(
                    _ATTEMPT.c.data_refresh_subject_attempt_id == attempt_id
                )
            )
            if existing is None:
                connection.execute(
                    insert(_ATTEMPT).values(
                        data_refresh_subject_attempt_id=attempt_id,
                        data_refresh_run_id=run.run_id,
                        subject_identity="listing_sid",
                        subject_key=subject_key,
                        provider_key=provider_key,
                        attempt_number=attempt_number,
                        status="running",
                        started_at=timestamp,
                    )
                )
        return attempt_id

    def finish_subject(
        self,
        run: ProductionRefreshRun,
        *,
        attempt_id: uuid.UUID,
        status: Literal["completed", "failed", "skipped"],
        source_snapshot_id: uuid.UUID | None = None,
        failure_code: str | None = None,
        failure_document: dict[str, object] | None = None,
        finished_at: datetime | None = None,
    ) -> None:
        timestamp = finished_at or datetime.now(UTC)
        if timestamp.tzinfo is None:
            raise ValueError("production refresh attempt timestamp must be timezone-aware")
        if status == "completed" and (source_snapshot_id is None or failure_code is not None):
            raise ValueError("completed subject requires a Source Snapshot and no failure")
        if status != "completed" and not failure_code:
            raise ValueError("non-completed subject requires a failure code")
        with self._engine.begin() as connection:
            self._require_fence(connection, run)
            result = connection.execute(
                update(_ATTEMPT)
                .where(
                    and_(
                        _ATTEMPT.c.data_refresh_subject_attempt_id == attempt_id,
                        _ATTEMPT.c.data_refresh_run_id == run.run_id,
                        _ATTEMPT.c.status == "running",
                    )
                )
                .values(
                    status=status,
                    source_snapshot_id=source_snapshot_id,
                    failure_code=failure_code,
                    failure_document=failure_document,
                    finished_at=timestamp,
                )
            )
            if result.rowcount != 1:
                raise ValueError("production refresh attempt is missing or already terminal")

    def complete(
        self,
        run: ProductionRefreshRun,
        *,
        summary_document: dict[str, object],
        knowledge_cutoff_at: datetime,
        finished_at: datetime | None = None,
    ) -> None:
        timestamp = finished_at or datetime.now(UTC)
        if timestamp.tzinfo is None or knowledge_cutoff_at.tzinfo is None:
            raise ValueError("production refresh completion must be timezone-aware")
        with self._engine.begin() as connection:
            self._require_fence(connection, run)
            counts = connection.execute(
                select(_ATTEMPT.c.status).where(_ATTEMPT.c.data_refresh_run_id == run.run_id)
            ).scalars().all()
            if not counts or any(status != "completed" for status in counts):
                raise ValueError("partial production refresh cannot complete")
            self._finish_run(
                connection,
                run,
                status="completed",
                timestamp=timestamp,
                summary_document=summary_document,
                knowledge_cutoff_at=knowledge_cutoff_at,
            )

    def fail(
        self,
        run: ProductionRefreshRun,
        *,
        failure_code: str,
        failure_document: dict[str, object],
        finished_at: datetime | None = None,
    ) -> None:
        timestamp = finished_at or datetime.now(UTC)
        if not failure_code.strip() or timestamp.tzinfo is None:
            raise ValueError("production refresh failure is invalid")
        with self._engine.begin() as connection:
            self._require_fence(connection, run)
            self._finish_run(
                connection,
                run,
                status="failed",
                timestamp=timestamp,
                summary_document={
                    "failure_code": failure_code,
                    "failure": failure_document,
                },
                knowledge_cutoff_at=None,
            )

    def get(self, run_id: uuid.UUID) -> ProductionRefreshRun:
        with self._engine.connect() as connection:
            row = (
                connection.execute(select(_RUN).where(_RUN.c.data_refresh_run_id == run_id))
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise LookupError(f"production refresh run was not found: {run_id}")
        plan_artifact_id = uuid.UUID(str(row["summary_document"]["plan_artifact_id"]))
        return ProductionRefreshRun(
            run_id=row["data_refresh_run_id"],
            plan_artifact_id=plan_artifact_id,
            status=row["status"],
            plan_fingerprint=row["plan_fingerprint"],
            lease_owner=row["lease_owner"],
            fencing_token=int(row["fencing_token"]),
        )

    def publish_provider_symbol_interval(
        self,
        run: ProductionRefreshRun,
        *,
        security_sid: uuid.UUID,
        listing_sid: uuid.UUID,
        provider_key: str,
        provider_symbol: str,
        first_evidenced_session: date,
        through_session: date,
        source_payload_hash: str,
    ) -> uuid.UUID | None:
        """Append a bounded dated identity interval backed by one exact response.

        The interval is never left open.  A later refresh can therefore append
        the next interval, while ticker changes remain representable without
        mutating old identity evidence.
        """

        if through_session < first_evidenced_session or not provider_key.strip():
            raise ValueError("provider identifier evidence interval is reversed")
        normalized_symbol = provider_symbol.strip().upper()
        with self._engine.begin() as connection:
            self._require_fence(connection, run)
            latest_end = connection.scalar(
                select(_IDENTIFIER.c.valid_to)
                .where(
                    and_(
                        _IDENTIFIER.c.security_sid == security_sid,
                        _IDENTIFIER.c.listing_sid == listing_sid,
                        _IDENTIFIER.c.provider_key == provider_key,
                        _IDENTIFIER.c.identifier_type == "provider_symbol",
                        _IDENTIFIER.c.identifier_value == normalized_symbol,
                    )
                )
                .order_by(_IDENTIFIER.c.valid_to.desc())
                .limit(1)
            )
            start = max(first_evidenced_session, latest_end or first_evidenced_session)
            end = through_session + timedelta(days=1)
            if end <= start:
                return None
            semantic = {
                "security_sid": security_sid,
                "listing_sid": listing_sid,
                "provider_key": provider_key,
                "identifier_type": "provider_symbol",
                "identifier_value": normalized_symbol,
                "valid_from": start,
                "valid_to": end,
                "source_payload_hash": source_payload_hash,
            }
            fingerprint = sha256_hexdigest(semantic)
            identifier_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"MigratoryBird-v0.24:provider-identifier:{fingerprint}",
            )
            connection.execute(
                insert(_IDENTIFIER).values(
                    identifier_interval_id=identifier_id,
                    security_sid=security_sid,
                    listing_sid=listing_sid,
                    provider_key=provider_key,
                    identifier_type="provider_symbol",
                    identifier_value=normalized_symbol,
                    valid_from=start,
                    valid_to=end,
                    evidence_fingerprint=fingerprint,
                )
            )
        return identifier_id

    @staticmethod
    def _require_fence(connection: Connection, run: ProductionRefreshRun) -> None:
        current = connection.execute(
            select(_RUN.c.data_refresh_run_id).where(
                and_(
                    _RUN.c.data_refresh_run_id == run.run_id,
                    _RUN.c.status == "running",
                    _RUN.c.lease_owner == run.lease_owner,
                    _RUN.c.fencing_token == run.fencing_token,
                )
            )
        ).scalar_one_or_none()
        if current is None:
            raise ValueError("production refresh fencing token is stale")

    @staticmethod
    def _finish_run(
        connection: Connection,
        run: ProductionRefreshRun,
        *,
        status: Literal["completed", "failed"],
        timestamp: datetime,
        summary_document: dict[str, object],
        knowledge_cutoff_at: datetime | None,
    ) -> None:
        prior_summary = connection.scalar(
            select(_RUN.c.summary_document).where(_RUN.c.data_refresh_run_id == run.run_id)
        )
        merged_summary = {**(prior_summary or {}), **summary_document}
        result = connection.execute(
            update(_RUN)
            .where(
                and_(
                    _RUN.c.data_refresh_run_id == run.run_id,
                    _RUN.c.status == "running",
                    _RUN.c.lease_owner == run.lease_owner,
                    _RUN.c.fencing_token == run.fencing_token,
                )
            )
            .values(
                status=status,
                finished_at=timestamp,
                knowledge_cutoff_at=(
                    knowledge_cutoff_at
                    if knowledge_cutoff_at is not None
                    else _RUN.c.knowledge_cutoff_at
                ),
                lease_owner=None,
                lease_expires_at=None,
                summary_document=merged_summary,
            )
        )
        if result.rowcount != 1:
            raise ValueError("production refresh completion lost its fencing token")
