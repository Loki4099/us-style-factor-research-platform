from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any, Literal, cast

from sqlalchemy import Engine, bindparam, text
from sqlalchemy.engine import Connection, RowMapping

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.lineage.service import ArtifactService, DependencyInput

RecommendationSourceKind = Literal["bootstrap_research", "completed_oos_decision"]


@dataclass(frozen=True, slots=True)
class RecommendationMember:
    ordinal: int
    member_role: Literal["risk", "defense", "reserve"]
    security_id: uuid.UUID | None
    asset_key: str
    asset_registry_release_id: uuid.UUID | None
    security_profile_id: uuid.UUID | None
    model_rank: int | None
    model_score: Decimal | None
    selected: bool
    retained_by_buffer: bool
    target_weight: Decimal


@dataclass(frozen=True, slots=True)
class CurrentRecommendationPublication:
    product_recommendation_id: uuid.UUID
    artifact_id: uuid.UUID
    product_enrollment_id: uuid.UUID
    recommendation_fingerprint: str
    source_kind: RecommendationSourceKind
    decision_session: date
    reused: bool


@dataclass(frozen=True, slots=True)
class RecommendationWorkClaim:
    recommendation_work_item_id: uuid.UUID
    recommendation_attempt_id: uuid.UUID
    product_enrollment_id: uuid.UUID
    cadence_session: date
    source_kind: RecommendationSourceKind
    attempt_number: int
    worker_key: str


class CurrentProductRecommendationPublicationService:
    """Quarantined legacy implementation pending the v0.24 Product redesign."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish_from_runtime(
        self,
        *,
        product_runtime_execution_id: uuid.UUID,
        source_kind: RecommendationSourceKind,
        source_product_decision_id: uuid.UUID | None = None,
    ) -> CurrentRecommendationPublication:
        policy: Any = None
        raise RuntimeError(
            "v0.24_product_runtime_unavailable: Product recommendations are disabled "
            "until the v0.24 Product runtime replaces this legacy path"
        )
        # The unreachable implementation below remains tagged v0.23 until its
        # replacement is complete; it must never be relabeled as v0.24.
        if (source_kind == "completed_oos_decision") != (
            source_product_decision_id is not None
        ):
            raise ValueError("Recommendation source Decision identity is inconsistent")
        with self._engine.connect() as connection:
            source = _load_source(
                connection,
                product_runtime_execution_id,
                source_kind=source_kind,
            )
            members, registry_artifact_id = _build_members(connection, source)
            validate_recommendation_members(members)
            decision_artifact_id = _source_decision_artifact(
                connection,
                source_product_decision_id,
            )
        selected_risk_count = sum(
            item.member_role == "risk" and item.selected for item in members
        )
        document: dict[str, Any] = {
            "schema_version": "v0.23.product_recommendation.v1",
            "recommendation_fingerprint": None,
            "source_kind": source_kind,
            "not_oos": source_kind == "bootstrap_research",
            "decision_session": source["session_date"].isoformat(),
            "decision_cutoff_at": source["decision_cutoff_at"].isoformat(),
            "data_known_at": source["data_known_at"].isoformat(),
            "member_count": len(members),
            "selected_risk_count": selected_risk_count,
            "ranking_source": policy.ranking.source,
            "read_time_reranking": policy.ranking.read_time_reranking,
            "current_input": {
                "dataset_channel": source["activation_channel_key"],
                "dataset_channel_activation_id": str(
                    source["dataset_channel_activation_id"]
                ),
                "dataset_publication_id": str(source["dataset_publication_id"]),
                "dataset_gate_assessment_id": str(
                    source["dataset_gate_assessment_id"]
                ),
                "input_snapshot_id": str(source["product_input_snapshot_id"]),
                "input_snapshot_fingerprint": source["snapshot_fingerprint"],
            },
            "target_identity": _target_identity(source),
        }
        semantic = {
            "contract_version": "v0.23.0",
            "continuity_policy_fingerprint": policy.fingerprint,
            "enrollment_fingerprint": source["enrollment_fingerprint"],
            "runtime_execution_fingerprint": source["execution_fingerprint"],
            "input_snapshot_fingerprint": source["snapshot_fingerprint"],
            "source_kind": source_kind,
            "source_product_decision_id": (
                str(source_product_decision_id)
                if source_product_decision_id is not None
                else None
            ),
            "members": [_member_semantic(item) for item in members],
            "document": document,
        }
        fingerprint = sha256_hexdigest(semantic)
        document["recommendation_fingerprint"] = fingerprint
        recommendation_id = uuid.uuid5(
            uuid.NAMESPACE_URL, f"bird:v0.23:product-recommendation:{fingerprint}"
        )
        dependencies = [
            DependencyInput(source["enrollment_artifact_id"], "product_enrollment", 0),
            DependencyInput(source["input_artifact_id"], "product_input_snapshot", 0),
            DependencyInput(source["runtime_artifact_id"], "product_runtime_execution", 0),
            DependencyInput(source["aggregation_artifact_id"], "aggregation_stage", 0),
            DependencyInput(source["strategy_artifact_id"], "strategy_stage", 0),
            DependencyInput(source["merge_artifact_id"], "merge_stage", 0),
            DependencyInput(registry_artifact_id, "asset_registry_release", 0),
        ]
        if source["defense_artifact_id"] is not None:
            dependencies.append(
                DependencyInput(source["defense_artifact_id"], "defense_stage", 0)
            )
        if decision_artifact_id is not None:
            dependencies.append(
                DependencyInput(decision_artifact_id, "source_product_decision", 0)
            )
        publication = ArtifactService(self._engine).publish(
            artifact_type="v023_product_recommendation",
            artifact_key=fingerprint,
            version_number=1,
            semantic_payload=semantic,
            content_payload=document,
            dependencies=tuple(dependencies),
            reason="publish immutable current Product Recommendation",
            draft_writer=partial(
                self._write,
                recommendation_id=recommendation_id,
                source=source,
                source_kind=source_kind,
                source_product_decision_id=source_product_decision_id,
                members=members,
                selected_risk_count=selected_risk_count,
                fingerprint=fingerprint,
                document=document,
            ),
            deterministic_artifact_id=True,
        )
        return CurrentRecommendationPublication(
            recommendation_id,
            publication.artifact_id,
            source["product_enrollment_id"],
            fingerprint,
            source_kind,
            source["session_date"],
            publication.reused,
        )

    def activate(
        self,
        publication: CurrentRecommendationPublication,
        *,
        effective_at: datetime,
        activation_reason: str,
    ) -> uuid.UUID:
        if effective_at.tzinfo is None or not activation_reason.strip():
            raise ValueError("Recommendation activation requires aware time and reason")
        with self._engine.begin() as connection:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": f"v023-recommendation-head:{publication.product_enrollment_id}"},
            )
            current = (
                connection.execute(
                    text(
                        """
                        SELECT product_recommendation_id,sequence_number
                          FROM product.v023_recommendation_head_activation
                         WHERE product_enrollment_id=:enrollment
                         ORDER BY sequence_number DESC LIMIT 1 FOR UPDATE
                        """
                    ),
                    {"enrollment": publication.product_enrollment_id},
                )
                .mappings()
                .one_or_none()
            )
            if current is not None and current["product_recommendation_id"] == (
                publication.product_recommendation_id
            ):
                return cast(
                    uuid.UUID,
                    connection.scalar(
                        text(
                            """
                            SELECT recommendation_head_activation_id
                              FROM product.v023_recommendation_head_activation
                             WHERE product_recommendation_id=:recommendation
                            """
                        ),
                        {"recommendation": publication.product_recommendation_id},
                    ),
                )
            previous = current["product_recommendation_id"] if current else None
            sequence = int(current["sequence_number"]) + 1 if current else 1
            semantic = {
                "product_enrollment_id": str(publication.product_enrollment_id),
                "product_recommendation_id": str(publication.product_recommendation_id),
                "previous_product_recommendation_id": (
                    str(previous) if previous is not None else None
                ),
                "sequence_number": sequence,
                "effective_at": effective_at.astimezone(UTC).isoformat(),
                "activation_reason": activation_reason.strip(),
            }
            fingerprint = sha256_hexdigest(semantic)
            activation_id = uuid.uuid5(
                uuid.NAMESPACE_URL, f"bird:v0.23:recommendation-head:{fingerprint}"
            )
            connection.execute(
                text(
                    """
                    INSERT INTO product.v023_recommendation_head_activation (
                      recommendation_head_activation_id,product_enrollment_id,
                      product_recommendation_id,previous_product_recommendation_id,
                      sequence_number,effective_at,activation_reason,
                      activation_fingerprint
                    ) VALUES (
                      :id,:enrollment,:recommendation,:previous,:sequence,:effective,
                      :reason,:fingerprint
                    )
                    """
                ),
                {
                    "id": activation_id,
                    "enrollment": publication.product_enrollment_id,
                    "recommendation": publication.product_recommendation_id,
                    "previous": previous,
                    "sequence": sequence,
                    "effective": effective_at.astimezone(UTC),
                    "reason": activation_reason.strip(),
                    "fingerprint": fingerprint,
                },
            )
            return activation_id

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        recommendation_id: uuid.UUID,
        source: RowMapping,
        source_kind: RecommendationSourceKind,
        source_product_decision_id: uuid.UUID | None,
        members: tuple[RecommendationMember, ...],
        selected_risk_count: int,
        fingerprint: str,
        document: dict[str, Any],
    ) -> None:
        connection.execute(
            text(
                """
                INSERT INTO product.v023_product_recommendation (
                  product_recommendation_id,artifact_id,product_enrollment_id,
                  execution_version_id,source_kind,source_product_decision_id,
                  source_product_input_snapshot_id,
                  source_product_runtime_execution_id,
                  source_merged_target_artifact_id,decision_session,
                  decision_cutoff_at,data_known_at,oos_eligible,member_count,
                  selected_risk_count,recommendation_document,
                  recommendation_fingerprint
                ) VALUES (
                  :id,:artifact,:enrollment,:execution,:source_kind,:source_decision,
                  :input,:runtime,:merge,:session,:cutoff,:known_at,:oos_eligible,
                  :member_count,:selected_count,CAST(:document AS jsonb),:fingerprint
                )
                """
            ),
            {
                "id": recommendation_id,
                "artifact": artifact_id,
                "enrollment": source["product_enrollment_id"],
                "execution": source["execution_version_id"],
                "source_kind": source_kind,
                "source_decision": source_product_decision_id,
                "input": source["product_input_snapshot_id"],
                "runtime": source["product_runtime_execution_id"],
                "merge": source["merge_artifact_id"],
                "session": source["session_date"],
                "cutoff": source["decision_cutoff_at"],
                "known_at": source["data_known_at"],
                "oos_eligible": source_kind == "completed_oos_decision",
                "member_count": len(members),
                "selected_count": selected_risk_count,
                "document": json.dumps(document, ensure_ascii=False),
                "fingerprint": fingerprint,
            },
        )
        for item in members:
            semantic = _member_semantic(item)
            connection.execute(
                text(
                    """
                    INSERT INTO product.v023_product_recommendation_member (
                      product_recommendation_id,ordinal,member_role,security_id,
                      asset_key,asset_registry_release_id,security_profile_id,
                      model_rank,model_score,selected,retained_by_buffer,
                      target_weight,member_document
                    ) VALUES (
                      :recommendation,:ordinal,:role,:security,:asset_key,:release,
                      :profile,:rank,:score,:selected,:retained,:weight,
                      CAST(:document AS jsonb)
                    )
                    """
                ),
                {
                    "recommendation": recommendation_id,
                    "ordinal": item.ordinal,
                    "role": item.member_role,
                    "security": item.security_id,
                    "asset_key": item.asset_key,
                    "release": item.asset_registry_release_id,
                    "profile": item.security_profile_id,
                    "rank": item.model_rank,
                    "score": item.model_score,
                    "selected": item.selected,
                    "retained": item.retained_by_buffer,
                    "weight": item.target_weight,
                    "document": json.dumps(semantic, ensure_ascii=False),
                },
            )


class RecommendationWorkLedger:
    """Durable claim/attempt state; Recommendation and Head identities stay immutable."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def enqueue(
        self,
        *,
        product_enrollment_id: uuid.UUID,
        cadence_session: date,
        source_kind: RecommendationSourceKind,
        available_at: datetime,
    ) -> uuid.UUID:
        if available_at.tzinfo is None:
            raise ValueError("Recommendation availability time must be timezone-aware")
        work_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            (
                "bird:v0.23:recommendation-work:"
                f"{product_enrollment_id}:{cadence_session}:{source_kind}"
            ),
        )
        with self._engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO product.v023_recommendation_work_item (
                      recommendation_work_item_id,product_enrollment_id,
                      cadence_session,source_kind,status,available_at,next_attempt_at
                    ) VALUES (
                      :id,:enrollment,:session,:source_kind,'pending',:available,:available
                    ) ON CONFLICT (
                      product_enrollment_id,cadence_session,source_kind
                    ) DO NOTHING
                    """
                ),
                {
                    "id": work_id,
                    "enrollment": product_enrollment_id,
                    "session": cadence_session,
                    "source_kind": source_kind,
                    "available": available_at.astimezone(UTC),
                },
            )
        return work_id

    def claim(
        self,
        *,
        worker_key: str,
        now: datetime,
        lease_seconds: int = 3600,
        max_attempts: int = 5,
    ) -> RecommendationWorkClaim | None:
        if (
            now.tzinfo is None
            or not worker_key.strip()
            or lease_seconds < 1
            or max_attempts < 1
        ):
            raise ValueError("Recommendation claim identity is invalid")
        with self._engine.begin() as connection:
            row = (
                connection.execute(
                    text(
                        """
                        SELECT work.*
                          FROM product.v023_recommendation_work_item work
                          JOIN product.v022_product_enrollment enrollment
                            ON enrollment.product_enrollment_id=work.product_enrollment_id
                          LEFT JOIN LATERAL (
                            SELECT event.to_lifecycle
                              FROM product.v022_enrollment_lifecycle_event event
                             WHERE event.product_enrollment_id=work.product_enrollment_id
                               AND event.effective_at<=:now
                             ORDER BY event.effective_at DESC,event.sequence_number DESC
                             LIMIT 1
                          ) lifecycle ON true
                         WHERE coalesce(lifecycle.to_lifecycle,'active')='active'
                           AND work.attempt_count<:max_attempts
                           AND coalesce((
                             SELECT attempt.root_cause_document->>'retryable'
                               FROM product.v023_recommendation_attempt attempt
                              WHERE attempt.recommendation_work_item_id=
                                    work.recommendation_work_item_id
                                AND attempt.status='failed'
                              ORDER BY attempt.attempt_number DESC LIMIT 1
                           ),'true')<>'false'
                           AND work.available_at<=:now AND work.next_attempt_at<=:now AND (
                            status IN ('pending','failed') OR
                            status='running' AND lease_expires_at<=:now
                          )
                         ORDER BY cadence_session,created_at
                         LIMIT 1 FOR UPDATE OF work SKIP LOCKED
                        """
                    ),
                    {"now": now.astimezone(UTC), "max_attempts": max_attempts},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            attempt_number = int(row["attempt_count"]) + 1
            attempt_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                (
                    "bird:v0.23:recommendation-attempt:"
                    f"{row['recommendation_work_item_id']}:{attempt_number}"
                ),
            )
            lease_expires = now.astimezone(UTC) + timedelta(seconds=lease_seconds)
            if row["status"] == "running":
                connection.execute(
                    text(
                        """
                        UPDATE product.v023_recommendation_attempt
                           SET status='failed',completed_at=:now,
                               root_cause_code='lease_expired',
                               root_cause_document='{"reason":"lease_expired"}'::jsonb,
                               updated_at=:now
                         WHERE recommendation_work_item_id=:work
                           AND status='running'
                        """
                    ),
                    {"now": now.astimezone(UTC), "work": row["recommendation_work_item_id"]},
                )
            connection.execute(
                text(
                    """
                    UPDATE product.v023_recommendation_work_item
                       SET status='running',attempt_count=:attempt,
                           lease_owner=:worker,lease_expires_at=:lease,
                           updated_at=:now
                     WHERE recommendation_work_item_id=:work
                    """
                ),
                {
                    "attempt": attempt_number,
                    "worker": worker_key.strip(),
                    "lease": lease_expires,
                    "now": now.astimezone(UTC),
                    "work": row["recommendation_work_item_id"],
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO product.v023_recommendation_attempt (
                      recommendation_attempt_id,recommendation_work_item_id,
                      attempt_number,status,worker_key,started_at
                    ) VALUES (:id,:work,:attempt,'running',:worker,:now)
                    """
                ),
                {
                    "id": attempt_id,
                    "work": row["recommendation_work_item_id"],
                    "attempt": attempt_number,
                    "worker": worker_key.strip(),
                    "now": now.astimezone(UTC),
                },
            )
            return RecommendationWorkClaim(
                row["recommendation_work_item_id"],
                attempt_id,
                row["product_enrollment_id"],
                row["cadence_session"],
                cast(RecommendationSourceKind, row["source_kind"]),
                attempt_number,
                worker_key.strip(),
            )

    def renew(
        self,
        claim: RecommendationWorkClaim,
        *,
        now: datetime,
        lease_seconds: int = 3600,
    ) -> None:
        if now.tzinfo is None or lease_seconds < 1:
            raise ValueError("Recommendation lease renewal is invalid")
        with self._engine.begin() as connection:
            _require_active_claim(connection, claim)
            result = connection.execute(
                text(
                    """
                    UPDATE product.v023_recommendation_work_item
                       SET lease_expires_at=:lease,updated_at=:now
                     WHERE recommendation_work_item_id=:work
                       AND lease_owner=:worker AND attempt_count=:attempt
                       AND status='running'
                    """
                ),
                {
                    "lease": now.astimezone(UTC) + timedelta(seconds=lease_seconds),
                    "now": now.astimezone(UTC),
                    "work": claim.recommendation_work_item_id,
                    "worker": claim.worker_key,
                    "attempt": claim.attempt_number,
                },
            )
            if result.rowcount != 1:
                raise ValueError("Recommendation work claim renewal lost its fence")

    def succeed(
        self,
        claim: RecommendationWorkClaim,
        *,
        recommendation_id: uuid.UUID,
        completed_at: datetime,
    ) -> None:
        if completed_at.tzinfo is None:
            raise ValueError("Recommendation completion time must be timezone-aware")
        with self._engine.begin() as connection:
            _require_active_claim(connection, claim)
            connection.execute(
                text(
                    """
                    UPDATE product.v023_recommendation_attempt
                       SET status='succeeded',completed_at=:completed,updated_at=:completed
                     WHERE recommendation_attempt_id=:attempt
                    """
                ),
                {
                    "completed": completed_at.astimezone(UTC),
                    "attempt": claim.recommendation_attempt_id,
                },
            )
            connection.execute(
                text(
                    """
                    UPDATE product.v023_recommendation_work_item
                       SET status='succeeded',succeeded_recommendation_id=:recommendation,
                           lease_owner=NULL,lease_expires_at=NULL,updated_at=:completed
                     WHERE recommendation_work_item_id=:work
                    """
                ),
                {
                    "recommendation": recommendation_id,
                    "completed": completed_at.astimezone(UTC),
                    "work": claim.recommendation_work_item_id,
                },
            )

    def fail(
        self,
        claim: RecommendationWorkClaim,
        *,
        root_cause_code: str,
        root_cause_document: dict[str, Any],
        failed_at: datetime,
        retry_at: datetime,
    ) -> None:
        if (
            failed_at.tzinfo is None
            or retry_at.tzinfo is None
            or retry_at < failed_at
            or not root_cause_code.strip()
        ):
            raise ValueError("Recommendation failure and retry identity is invalid")
        encoded = json.dumps(root_cause_document, ensure_ascii=False)
        with self._engine.begin() as connection:
            _require_active_claim(connection, claim)
            connection.execute(
                text(
                    """
                    UPDATE product.v023_recommendation_attempt
                       SET status='failed',completed_at=:failed,
                           root_cause_code=:code,
                           root_cause_document=CAST(:document AS jsonb),updated_at=:failed
                     WHERE recommendation_attempt_id=:attempt
                    """
                ),
                {
                    "failed": failed_at.astimezone(UTC),
                    "code": root_cause_code.strip(),
                    "document": encoded,
                    "attempt": claim.recommendation_attempt_id,
                },
            )
            connection.execute(
                text(
                    """
                    UPDATE product.v023_recommendation_work_item
                       SET status='failed',next_attempt_at=:retry,
                           lease_owner=NULL,lease_expires_at=NULL,
                           first_root_cause_code=COALESCE(first_root_cause_code,:code),
                           first_root_cause_document=COALESCE(
                             first_root_cause_document,CAST(:document AS jsonb)
                           ),updated_at=:failed
                     WHERE recommendation_work_item_id=:work
                    """
                ),
                {
                    "retry": retry_at.astimezone(UTC),
                    "code": root_cause_code.strip(),
                    "document": encoded,
                    "failed": failed_at.astimezone(UTC),
                    "work": claim.recommendation_work_item_id,
                },
            )


def _load_source(
    connection: Connection,
    runtime_id: uuid.UUID,
    *,
    source_kind: RecommendationSourceKind,
) -> RowMapping:
    row = (
        connection.execute(
            text(
                """
                SELECT runtime.product_runtime_execution_id,runtime.execution_fingerprint,
                       runtime.artifact_id AS runtime_artifact_id,
                       input.product_input_snapshot_id,input.snapshot_fingerprint,
                       input.artifact_id AS input_artifact_id,input.inputs_available_at,
                       input.snapshot_document,input.dataset_publication_id,
                       input.dataset_gate_assessment_id,input.input_end,
                       input.decision_cutoff_at AS input_decision_cutoff_at,
                       activation.dataset_channel_activation_id,
                       activation.channel_key AS activation_channel_key,
                       activation.dataset_publication_id AS activation_dataset_id,
                       activation.gate_assessment_id AS activation_gate_id,
                       activation.activated_at AS activation_activated_at,
                       input.product_enrollment_id,input.execution_version_id,
                       enrollment.artifact_id AS enrollment_artifact_id,
                       enrollment.enrollment_fingerprint,
                       branch.defense_version_id,
                       aggregation_version.execution_mode AS aggregation_execution_mode,
                       context.timing_policy_version_id,
                       context.allocation_policy_version_id,
                       session.session_date,session.decision_cutoff_at,
                       aggregation.artifact_id AS aggregation_artifact_id,
                       aggregation.input_count AS aggregation_input_count,
                       aggregation.stage_document AS aggregation_document,
                       strategy.artifact_id AS strategy_artifact_id,
                       strategy.input_count AS strategy_input_count,
                       strategy.stage_document AS strategy_document,
                       defense.artifact_id AS defense_artifact_id,
                       defense.input_count AS defense_input_count,
                       merge.artifact_id AS merge_artifact_id,
                       merge.input_count AS merge_input_count,
                       merge.stage_document AS merge_document,
                       (SELECT array_agg(stage_input.role ORDER BY stage_input.ordinal)
                          FROM product.v022_product_runtime_stage_input stage_input
                         WHERE stage_input.product_runtime_stage_id=
                               aggregation.product_runtime_stage_id) AS aggregation_input_roles,
                       (SELECT state.execution_version_id
                          FROM product.v022_product_runtime_stage_input stage_input
                          JOIN product.v022_product_ensemble_state state
                            ON state.artifact_id=stage_input.input_artifact_id
                         WHERE stage_input.product_runtime_stage_id=
                               aggregation.product_runtime_stage_id
                           AND stage_input.role='active_model_state'
                         ORDER BY stage_input.ordinal DESC LIMIT 1)
                         AS aggregation_model_state_execution_version_id,
                       (SELECT array_agg(stage_input.role ORDER BY stage_input.ordinal)
                          FROM product.v022_product_runtime_stage_input stage_input
                         WHERE stage_input.product_runtime_stage_id=
                               strategy.product_runtime_stage_id) AS strategy_input_roles,
                       (SELECT array_agg(stage_input.role ORDER BY stage_input.ordinal)
                          FROM product.v022_product_runtime_stage_input stage_input
                         WHERE stage_input.product_runtime_stage_id=
                               defense.product_runtime_stage_id) AS defense_input_roles,
                       (SELECT array_agg(stage_input.role ORDER BY stage_input.ordinal)
                          FROM product.v022_product_runtime_stage_input stage_input
                         WHERE stage_input.product_runtime_stage_id=
                               merge.product_runtime_stage_id) AS merge_input_roles,
                       greatest(input.inputs_available_at,runtime_artifact.published_at,
                                aggregation_artifact.published_at,
                                strategy_artifact.published_at,
                                merge_artifact.published_at,
                                defense_artifact.published_at) AS data_known_at
                  FROM product.v022_product_runtime_execution runtime
                  JOIN lineage.artifact runtime_artifact
                    ON runtime_artifact.artifact_id=runtime.artifact_id
                   AND runtime_artifact.status='published'
                  JOIN product.v022_product_input_snapshot input
                    ON input.product_input_snapshot_id=runtime.product_input_snapshot_id
                  LEFT JOIN LATERAL (
                    SELECT current_activation.dataset_channel_activation_id,
                           current_activation.channel_key,
                           current_activation.dataset_publication_id,
                           current_activation.gate_assessment_id,
                           current_activation.activated_at
                      FROM lineage.artifact_dependency activation_dependency
                      JOIN data.v023_dataset_channel_activation current_activation
                        ON current_activation.activation_artifact_id=
                           activation_dependency.depends_on_artifact_id
                      JOIN lineage.artifact activation_artifact
                        ON activation_artifact.artifact_id=
                           current_activation.activation_artifact_id
                       AND activation_artifact.status='published'
                     WHERE activation_dependency.artifact_id=input.artifact_id
                       AND activation_dependency.role='dataset_channel_activation'
                       AND current_activation.dataset_publication_id=
                           input.dataset_publication_id
                       AND current_activation.gate_assessment_id=
                           input.dataset_gate_assessment_id
                     LIMIT 1
                  ) activation ON true
                  JOIN product.v022_product_enrollment enrollment
                    ON enrollment.product_enrollment_id=input.product_enrollment_id
                  JOIN product.v022_execution_version execution
                    ON execution.execution_version_id=input.execution_version_id
                  JOIN experiment.v022_research_configuration_snapshot configuration
                    ON configuration.configuration_snapshot_id=
                       execution.configuration_snapshot_id
                  JOIN strategy.v022_compiled_strategy_branch branch
                    ON branch.compiled_strategy_branch_id=
                       configuration.compiled_strategy_branch_id
                  JOIN workspace.compiled_aggregation_instance aggregation_instance
                    ON aggregation_instance.compiled_aggregation_instance_id=
                       branch.compiled_aggregation_instance_id
                  JOIN aggregation.aggregation_version aggregation_version
                    ON aggregation_version.aggregation_version_id=
                       aggregation_instance.aggregation_version_id
                  LEFT JOIN experiment.v022_configuration_execution_context_binding context
                    ON context.configuration_snapshot_id=
                       configuration.configuration_snapshot_id
                  JOIN product.v022_decision_schedule_session session
                    ON session.decision_session_id=runtime.decision_session_id
                  JOIN product.v022_product_runtime_stage aggregation
                    ON aggregation.product_runtime_execution_id=
                       runtime.product_runtime_execution_id
                   AND aggregation.stage_kind='aggregation'
                  JOIN lineage.artifact aggregation_artifact
                    ON aggregation_artifact.artifact_id=aggregation.artifact_id
                   AND aggregation_artifact.status='published'
                  JOIN product.v022_product_runtime_stage strategy
                    ON strategy.product_runtime_execution_id=
                       runtime.product_runtime_execution_id
                   AND strategy.stage_kind='strategy'
                  JOIN lineage.artifact strategy_artifact
                    ON strategy_artifact.artifact_id=strategy.artifact_id
                   AND strategy_artifact.status='published'
                  LEFT JOIN product.v022_product_runtime_stage defense
                    ON defense.product_runtime_execution_id=
                       runtime.product_runtime_execution_id
                   AND defense.stage_kind='defense'
                  LEFT JOIN lineage.artifact defense_artifact
                    ON defense_artifact.artifact_id=defense.artifact_id
                   AND defense_artifact.status='published'
                  JOIN product.v022_product_runtime_stage merge
                    ON merge.product_runtime_execution_id=runtime.product_runtime_execution_id
                   AND merge.stage_kind='merge'
                  JOIN lineage.artifact merge_artifact
                    ON merge_artifact.artifact_id=merge.artifact_id
                   AND merge_artifact.status='published'
                 WHERE runtime.product_runtime_execution_id=:runtime
                """
            ),
            {"runtime": runtime_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise LookupError(f"Completed Product runtime not found: {runtime_id}")
    _validate_runtime_configuration_closure(row)
    _validate_current_input_identity(row, source_kind=source_kind)
    return row


def _validate_current_input_identity(
    source: RowMapping | dict[str, Any],
    *,
    source_kind: RecommendationSourceKind,
) -> None:
    document = cast(dict[str, Any], source["snapshot_document"])
    expected_purpose = (
        "bootstrap_research"
        if source_kind == "bootstrap_research"
        else "prospective_oos"
    )
    if (
        source["activation_channel_key"] != "product_consumable"
        or source["dataset_channel_activation_id"] is None
        or source["activation_dataset_id"] != source["dataset_publication_id"]
        or source["activation_gate_id"] != source["dataset_gate_assessment_id"]
        or source["input_end"] != source["session_date"]
        or source["input_decision_cutoff_at"] != source["decision_cutoff_at"]
        or source["activation_activated_at"] > source["data_known_at"]
        or document.get("input_purpose") != expected_purpose
        or document.get("dataset_channel_activation_id")
        != str(source["dataset_channel_activation_id"])
        or document.get("dataset_publication_id")
        != str(source["dataset_publication_id"])
    ):
        raise ValueError(
            "Recommendation must use the exact current product_consumable input snapshot"
        )


def _validate_runtime_configuration_closure(source: RowMapping) -> None:
    aggregation_roles = list(source["aggregation_input_roles"] or [])
    if (
        len(aggregation_roles) < 2
        or aggregation_roles[0] != "runtime_execution"
        or int(source["aggregation_input_count"]) != len(aggregation_roles)
    ):
        raise ValueError("Recommendation Aggregation stage dependencies are incomplete")
    execution_mode = str(source["aggregation_execution_mode"])
    if execution_mode == "deterministic":
        if any(role != "processing_manifest" for role in aggregation_roles[1:]):
            raise ValueError(
                "Recommendation deterministic Aggregation dependencies are invalid"
            )
        if source["aggregation_model_state_execution_version_id"] is not None:
            raise ValueError(
                "Recommendation deterministic Aggregation cannot use Model State"
            )
    elif execution_mode == "supervised":
        if (
            len(aggregation_roles) < 3
            or aggregation_roles[-1] != "active_model_state"
            or any(role != "processing_manifest" for role in aggregation_roles[1:-1])
            or source["aggregation_model_state_execution_version_id"]
            != source["execution_version_id"]
        ):
            raise ValueError(
                "Recommendation supervised Aggregation lacks its exact final Model State"
            )
    else:
        raise ValueError("Recommendation Aggregation execution mode is unsupported")
    defended = source["defense_version_id"] is not None
    if defended != (source["defense_artifact_id"] is not None):
        raise ValueError(
            "Recommendation runtime defense stage does not match the frozen Product configuration"
        )
    if defended and any(
        source[key] is None
        for key in ("timing_policy_version_id", "allocation_policy_version_id")
    ):
        raise ValueError("Recommendation runtime has an incomplete frozen Defense identity")
    expected_strategy_roles = ["runtime_execution", "aggregation_output"]
    if list(source["strategy_input_roles"] or []) != expected_strategy_roles:
        raise ValueError("Recommendation Strategy stage dependencies are incomplete")
    expected_merge_roles = ["runtime_execution", "strategy_target"]
    if defended:
        expected_merge_roles.append("defense_decision")
        if list(source["defense_input_roles"] or []) != ["runtime_execution"]:
            raise ValueError("Recommendation Defense stage dependencies are incomplete")
    if list(source["merge_input_roles"] or []) != expected_merge_roles:
        raise ValueError("Recommendation Merge stage dependencies do not match Defense")
    expected_merge_count = 3 if defended else 2
    if (
        int(source["strategy_input_count"]) != 2
        or int(source["merge_input_count"]) != expected_merge_count
    ):
        raise ValueError("Recommendation runtime stage input counts are inconsistent")


def _build_members(
    connection: Connection, source: RowMapping
) -> tuple[tuple[RecommendationMember, ...], uuid.UUID]:
    aggregation = cast(dict[str, Any], source["aggregation_document"])[
        "payload_document"
    ]["points"]
    strategy_rows = cast(dict[str, Any], source["strategy_document"])[
        "payload_document"
    ]["document"]["rows"]
    merge_payload = cast(dict[str, Any], source["merge_document"])["payload_document"][
        "document"
    ]
    decision_text = source["session_date"].isoformat()
    scores = {
        str(item["asset_key"]): (
            Decimal(str(item["signal_value"]))
            if item.get("signal_value") is not None
            else None
        )
        for item in aggregation
        if item["decision_date"] == decision_text
    }
    selected_rows = {
        str(item["asset_key"]): item
        for item in strategy_rows
        if item["decision_date"] == decision_text
    }
    targets = {
        str(item["asset_key"]): Decimal(str(item["target_weight"]))
        for item in merge_payload["ordered_net_asset_targets"]
        if item["decision_date"] == decision_text
    }
    ordered_risk = sorted(
        scores,
        key=lambda key: (
            scores[key] is None,
            -(scores[key] or Decimal(0)),
            key,
        ),
    )
    input_rows = tuple(
        connection.execute(
            text(
                """
                SELECT security_id,asset_key
                  FROM product.v022_product_input_member
                 WHERE product_input_snapshot_id=:snapshot
                   AND NOT is_uniformly_excluded
                 ORDER BY ordinal
                """
            ),
            {"snapshot": source["product_input_snapshot_id"]},
        ).mappings()
    )
    security_by_key = {row["asset_key"]: row["security_id"] for row in input_rows}
    missing = set(ordered_risk) - set(security_by_key)
    if missing:
        raise ValueError(f"Recommendation ranking assets are absent from exact input: {missing}")
    ranking_security_ids = tuple(security_by_key[key] for key in ordered_risk)
    release = (
        connection.execute(
            text(
                """
                SELECT release.asset_registry_release_id,release.artifact_id
                  FROM catalog.asset_registry_release release
                  JOIN lineage.artifact artifact ON artifact.artifact_id=release.artifact_id
                   AND artifact.status='published'
                  JOIN catalog.security_profile profile
                    ON profile.asset_registry_release_id=release.asset_registry_release_id
                 WHERE profile.security_id IN :security_ids
                 GROUP BY release.asset_registry_release_id,release.artifact_id,
                          release.version_number
                HAVING count(DISTINCT profile.security_id)=:security_count
                 ORDER BY release.version_number DESC LIMIT 1
                """
            ).bindparams(bindparam("security_ids", expanding=True)),
            {
                "security_ids": ranking_security_ids,
                "security_count": len(ranking_security_ids),
            },
        )
        .mappings()
        .one_or_none()
    )
    if release is None:
        raise ValueError("No exact Asset Registry release covers Recommendation members")
    profiles = {
        row["security_id"]: row["security_profile_id"]
        for row in connection.execute(
            text(
                """
                SELECT security_id,security_profile_id
                  FROM catalog.security_profile
                 WHERE asset_registry_release_id=:release
                """
            ),
            {"release": release["asset_registry_release_id"]},
        ).mappings()
    }
    members: list[RecommendationMember] = []
    for rank, asset_key in enumerate(ordered_risk, 1):
        selected = selected_rows.get(asset_key)
        security_id = security_by_key[asset_key]
        members.append(
            RecommendationMember(
                len(members),
                "risk",
                security_id,
                asset_key,
                release["asset_registry_release_id"],
                profiles[security_id],
                rank,
                scores[asset_key],
                selected is not None,
                bool(selected and selected.get("retained_by_buffer")),
                targets.get(asset_key, Decimal(0)),
            )
        )
    contributions = merge_payload["ordered_sleeve_contributions"]
    defense_asset_keys = sorted(
        {
            str(item["asset_key"])
            for item in contributions
            if item["decision_date"] == decision_text
            and item["sleeve_role"] == "defense"
            and item.get("asset_id") is not None
        }
        - set(scores)
    )
    if defense_asset_keys:
        defense_security = {
            row["security_key"]: row["security_id"]
            for row in connection.execute(
                text(
                    "SELECT security_id,security_key FROM catalog.security "
                    "WHERE security_key IN :keys"
                ).bindparams(bindparam("keys", expanding=True)),
                {"keys": tuple(defense_asset_keys)},
            ).mappings()
        }
        for asset_key in defense_asset_keys:
            security_id = defense_security[asset_key]
            profile = profiles.get(security_id)
            if profile is None:
                profile = connection.scalar(
                    text(
                        "SELECT security_profile_id FROM catalog.security_profile "
                        "WHERE asset_registry_release_id=:release AND security_id=:security"
                    ),
                    {
                        "release": release["asset_registry_release_id"],
                        "security": security_id,
                    },
                )
            if profile is None:
                raise ValueError("Defense member is absent from exact Asset Registry release")
            members.append(
                RecommendationMember(
                    len(members),
                    "defense",
                    security_id,
                    asset_key,
                    release["asset_registry_release_id"],
                    cast(uuid.UUID, profile),
                    None,
                    None,
                    targets.get(asset_key, Decimal(0)) > 0,
                    False,
                    targets.get(asset_key, Decimal(0)),
                )
            )
    reserve_rows = [
        item
        for item in merge_payload["reserve_target"]
        if item["decision_date"] == decision_text
    ]
    reserve_weight = Decimal(str(reserve_rows[0]["reserve_target_weight"]))
    members.append(
        RecommendationMember(
            len(members),
            "reserve",
            None,
            "__reserve__",
            None,
            None,
            None,
            None,
            reserve_weight > 0,
            False,
            reserve_weight,
        )
    )
    return tuple(members), release["artifact_id"]


def _source_decision_artifact(
    connection: Connection, decision_id: uuid.UUID | None
) -> uuid.UUID | None:
    if decision_id is None:
        return None
    return cast(
        uuid.UUID | None,
        connection.scalar(
            text(
                "SELECT artifact_id FROM product.v022_product_decision "
                "WHERE product_decision_id=:decision"
            ),
            {"decision": decision_id},
        ),
    )


def _target_identity(source: RowMapping) -> dict[str, Any]:
    payload = cast(dict[str, Any], source["merge_document"])["payload_document"][
        "document"
    ]
    decision_text = source["session_date"].isoformat()
    return next(
        item for item in payload["decision_identity"] if item["decision_date"] == decision_text
    )


def _member_semantic(item: RecommendationMember) -> dict[str, Any]:
    return {
        "ordinal": item.ordinal,
        "member_role": item.member_role,
        "security_id": str(item.security_id) if item.security_id else None,
        "asset_key": item.asset_key,
        "asset_registry_release_id": (
            str(item.asset_registry_release_id) if item.asset_registry_release_id else None
        ),
        "security_profile_id": (
            str(item.security_profile_id) if item.security_profile_id else None
        ),
        "model_rank": item.model_rank,
        "model_score": str(item.model_score) if item.model_score is not None else None,
        "selected": item.selected,
        "retained_by_buffer": item.retained_by_buffer,
        "target_weight": str(item.target_weight),
    }


def validate_recommendation_members(
    members: tuple[RecommendationMember, ...],
) -> None:
    if not members or tuple(item.ordinal for item in members) != tuple(range(len(members))):
        raise ValueError("Recommendation member ordinals must be nonempty and contiguous")
    identities = {(item.member_role, item.asset_key) for item in members}
    if len(identities) != len(members):
        raise ValueError("Recommendation member identities must be unique")
    risk = tuple(item for item in members if item.member_role == "risk")
    if not risk or tuple(item.model_rank for item in risk) != tuple(range(1, len(risk) + 1)):
        raise ValueError("Recommendation risk ranks must be complete and contiguous")
    if any(
        item.target_weight < 0
        or item.target_weight > 1
        or not item.target_weight.is_finite()
        or (item.model_score is not None and not item.model_score.is_finite())
        or (not item.selected and item.target_weight != 0)
        for item in members
    ):
        raise ValueError("Recommendation member score or target weight is invalid")
    if sum((item.target_weight for item in members), Decimal(0)) != Decimal(1):
        raise ValueError("Recommendation target weights must sum exactly to one")


def _require_active_claim(
    connection: Connection,
    claim: RecommendationWorkClaim,
    *,
    require_unexpired: bool = True,
) -> None:
    valid = connection.scalar(
        text(
            """
            SELECT EXISTS (
              SELECT 1
                FROM product.v023_recommendation_work_item work
                JOIN product.v023_recommendation_attempt attempt
                  ON attempt.recommendation_work_item_id=
                     work.recommendation_work_item_id
               WHERE work.recommendation_work_item_id=:work
                 AND attempt.recommendation_attempt_id=:attempt
                  AND work.status='running' AND attempt.status='running'
                  AND work.attempt_count=attempt.attempt_number
                  AND work.attempt_count=:attempt_number
                  AND work.lease_owner=:worker
                  AND (:require_unexpired=false OR work.lease_expires_at>now())
            )
            """
        ),
        {
            "work": claim.recommendation_work_item_id,
            "attempt": claim.recommendation_attempt_id,
            "attempt_number": claim.attempt_number,
            "worker": claim.worker_key,
            "require_unexpired": require_unexpired,
        },
    )
    if valid is not True:
        raise ValueError("Recommendation work claim is no longer active")
