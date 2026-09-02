# ruff: noqa: E501
from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection, RowMapping

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.runtime.payload_runtime import LocalPayloadObjectStore
from style_rotation.runtime.retention_lock import v022_retention_guard
from style_rotation.runtime.source_identity import current_python_source_fingerprint


class ProductDeletionConflict(RuntimeError):
    """The requested Product cannot be deleted without crossing its frozen boundary."""


@dataclass(frozen=True, slots=True)
class ProductDeletion:
    product_enrollment_id: uuid.UUID
    product_key: str
    execution_version_number: int
    deleted_business_rows: int
    deleted_artifacts: int


@dataclass(frozen=True, slots=True)
class ProductDeletionInspection:
    product_enrollment_id: uuid.UUID
    expected_sequence: int
    product_key: str
    execution_version_id: uuid.UUID
    execution_version_number: int
    source_fingerprint: str
    schema_fingerprint: str
    data_fingerprint: str
    table_counts: dict[str, int]
    blockers: tuple[str, ...]
    fingerprint: str


class ProductDeletionService:
    """Physically remove one Product enrollment and Product-owned history.

    Upstream Graph, Suite, Result Evidence, Dataset, Catalog and model-training
    identities are deliberately excluded.  The advisory retention lock prevents
    promotion or research GC from racing the transaction.
    """

    def __init__(
        self,
        engine: Engine,
        *,
        payload_directory: str | Path | None = None,
    ) -> None:
        self._engine = engine
        self._object_store = (
            LocalPayloadObjectStore(Path(payload_directory))
            if payload_directory is not None
            else None
        )

    def inspect(
        self,
        product_enrollment_id: uuid.UUID,
        *,
        expected_sequence: int,
    ) -> ProductDeletionInspection:
        """Freeze the exact Product preimage without mutating it."""

        if expected_sequence < 1:
            raise ValueError("Product deletion expected_sequence must be positive")
        with self._engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            row = connection.execute(
                text(
                    """
                    SELECT enrollment.execution_version_id,execution.version_number,
                           definition.product_key,
                           coalesce(lifecycle.next_sequence,1) AS next_sequence
                      FROM product.v022_product_enrollment enrollment
                      JOIN product.v022_execution_version execution
                        ON execution.execution_version_id=enrollment.execution_version_id
                      JOIN product.v022_product_definition definition
                        ON definition.product_definition_id=execution.product_definition_id
                      LEFT JOIN LATERAL (
                        SELECT max(event.sequence_number)+1 AS next_sequence
                          FROM product.v022_enrollment_lifecycle_event event
                         WHERE event.product_enrollment_id=enrollment.product_enrollment_id
                      ) lifecycle ON true
                     WHERE enrollment.product_enrollment_id=:enrollment
                    """
                ),
                {"enrollment": product_enrollment_id},
            ).mappings().one_or_none()
            if row is None:
                raise LookupError(f"Current Product Enrollment not found: {product_enrollment_id}")
            blockers: list[str] = []
            if int(row["next_sequence"]) != expected_sequence:
                blockers.append(
                    "sequence_conflict:"
                    f"expected={expected_sequence}:actual={row['next_sequence']}"
                )
            if connection.scalar(
                text(
                    "SELECT 1 FROM workspace.v022_shadow_representative "
                    "WHERE product_enrollment_id=:enrollment LIMIT 1"
                ),
                {"enrollment": product_enrollment_id},
            ) is not None:
                blockers.append("shadow_plan_reference")
            count_queries = {
                "enrollment": "SELECT count(*) FROM product.v022_product_enrollment WHERE product_enrollment_id=:enrollment",
                "lifecycle": "SELECT count(*) FROM product.v022_enrollment_lifecycle_event WHERE product_enrollment_id=:enrollment",
                "input_snapshot": "SELECT count(*) FROM product.v022_product_input_snapshot WHERE product_enrollment_id=:enrollment",
                "runtime_execution": "SELECT count(*) FROM product.v022_product_runtime_execution execution JOIN product.v022_product_input_snapshot snapshot USING(product_input_snapshot_id) WHERE snapshot.product_enrollment_id=:enrollment",
                "recommendation_work": "SELECT count(*) FROM product.v023_recommendation_work_item WHERE product_enrollment_id=:enrollment",
                "recommendation": "SELECT count(*) FROM product.v023_product_recommendation WHERE product_enrollment_id=:enrollment",
                "head": "SELECT count(*) FROM product.v023_recommendation_head_activation WHERE product_enrollment_id=:enrollment",
                "payload_outbox": "SELECT count(*) FROM ops.v023_product_payload_deletion_outbox WHERE product_enrollment_id=:enrollment",
            }
            table_counts = {
                key: int(connection.scalar(text(sql), {"enrollment": product_enrollment_id}) or 0)
                for key, sql in count_queries.items()
            }
            schema_rows = tuple(
                connection.execute(
                    text(
                        "SELECT table_schema,table_name,column_name,data_type "
                        "FROM information_schema.columns WHERE table_schema IN ('product','ops') "
                        "AND table_name IN ('v022_product_enrollment','v022_product_runtime_execution',"
                        "'v023_recommendation_work_item','v023_product_recommendation',"
                        "'v023_recommendation_head_activation','v023_product_payload_deletion_outbox') "
                        "ORDER BY table_schema,table_name,ordinal_position"
                    )
                ).mappings()
            )
        source_fingerprint = current_python_source_fingerprint()
        schema_fingerprint = sha256_hexdigest([dict(item) for item in schema_rows])
        data_document = {
            "product_enrollment_id": str(product_enrollment_id),
            "expected_sequence": expected_sequence,
            "product_key": str(row["product_key"]),
            "execution_version_id": str(row["execution_version_id"]),
            "execution_version_number": int(row["version_number"]),
            "table_counts": table_counts,
            "blockers": sorted(blockers),
        }
        data_fingerprint = sha256_hexdigest(data_document)
        fingerprint = sha256_hexdigest(
            {
                "source": source_fingerprint,
                "schema": schema_fingerprint,
                "data": data_fingerprint,
            }
        )
        return ProductDeletionInspection(
            product_enrollment_id=product_enrollment_id,
            expected_sequence=expected_sequence,
            product_key=str(row["product_key"]),
            execution_version_id=row["execution_version_id"],
            execution_version_number=int(row["version_number"]),
            source_fingerprint=source_fingerprint,
            schema_fingerprint=schema_fingerprint,
            data_fingerprint=data_fingerprint,
            table_counts=table_counts,
            blockers=tuple(sorted(blockers)),
            fingerprint=fingerprint,
        )

    def execute(
        self,
        inspection: ProductDeletionInspection,
        *,
        reason: str,
        requested_by: str,
    ) -> ProductDeletion:
        """Delete only if the immutable preimage still matches exactly."""

        current = self.inspect(
            inspection.product_enrollment_id,
            expected_sequence=inspection.expected_sequence,
        )
        if current.fingerprint != inspection.fingerprint:
            raise ProductDeletionConflict("Product deletion inspection is stale")
        if current.blockers:
            raise ProductDeletionConflict(
                "Product deletion inspection has blockers: " + ",".join(current.blockers)
            )
        return self.delete(
            inspection.product_enrollment_id,
            expected_sequence=inspection.expected_sequence,
            reason=reason,
            requested_by=requested_by,
        )

    def verify(self, inspection: ProductDeletionInspection) -> dict[str, int | bool]:
        """Prove that the Product row and its payload-deletion work are absent."""

        self.drain_pending_payload_deletions(inspection.product_enrollment_id)
        with self._engine.connect() as connection:
            enrollment_count = int(
                connection.scalar(
                    text(
                        "SELECT count(*) FROM product.v022_product_enrollment "
                        "WHERE product_enrollment_id=:enrollment"
                    ),
                    {"enrollment": inspection.product_enrollment_id},
                )
                or 0
            )
            outbox_count = int(
                connection.scalar(
                    text(
                        "SELECT count(*) FROM ops.v023_product_payload_deletion_outbox "
                        "WHERE product_enrollment_id=:enrollment"
                    ),
                    {"enrollment": inspection.product_enrollment_id},
                )
                or 0
            )
        verified = enrollment_count == 0 and outbox_count == 0
        if not verified:
            raise ProductDeletionConflict(
                "Product deletion verification failed: "
                f"enrollment={enrollment_count},outbox={outbox_count}"
            )
        return {
            "verified": True,
            "enrollment_count": enrollment_count,
            "payload_deletion_outbox_count": outbox_count,
        }

    def delete(
        self,
        product_enrollment_id: uuid.UUID,
        *,
        expected_sequence: int,
        reason: str,
        requested_by: str,
    ) -> ProductDeletion:
        if expected_sequence < 1:
            raise ValueError("Product deletion expected_sequence must be positive")
        if not reason.strip() or not requested_by.strip():
            raise ValueError("Product deletion requires an explicit reason and requester")
        with v022_retention_guard(self._engine), self._engine.begin() as connection:
            row = (
                connection.execute(
                    text(
                        """
                        SELECT enrollment.execution_version_id,
                               enrollment.qualification_version_id,
                               enrollment.monitoring_policy_version_id,
                               enrollment.decision_schedule_version_id,
                               execution.product_definition_id,
                               execution.version_number,definition.product_key,
                               coalesce(lifecycle.next_sequence,1) AS next_sequence
                          FROM product.v022_product_enrollment enrollment
                          JOIN product.v022_execution_version execution
                            ON execution.execution_version_id=enrollment.execution_version_id
                          JOIN product.v022_product_definition definition
                            ON definition.product_definition_id=execution.product_definition_id
                          LEFT JOIN LATERAL (
                            SELECT max(event.sequence_number)+1 AS next_sequence
                              FROM product.v022_enrollment_lifecycle_event event
                             WHERE event.product_enrollment_id=
                                   enrollment.product_enrollment_id
                          ) lifecycle ON true
                         WHERE enrollment.product_enrollment_id=:enrollment
                         FOR UPDATE OF enrollment
                        """
                    ),
                    {"enrollment": product_enrollment_id},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise LookupError(f"Current Product Enrollment not found: {product_enrollment_id}")
            if int(row["next_sequence"]) != expected_sequence:
                raise ProductDeletionConflict(
                    "Product deletion sequence conflict: "
                    f"expected {expected_sequence}, current next is {row['next_sequence']}"
                )
            shadow_reference = connection.scalar(
                text(
                    "SELECT 1 FROM workspace.v022_shadow_representative "
                    "WHERE product_enrollment_id=:enrollment LIMIT 1"
                ),
                {"enrollment": product_enrollment_id},
            )
            if shadow_reference is not None:
                raise ProductDeletionConflict(
                    "Product is still bound to a frozen Shadow Plan and cannot be purged"
                )

            connection.execute(
                text(
                    "SELECT set_config('style_rotation.product_purge',"
                    "'v0.23-product-purge',true)"
                )
            )
            self._prepare_identity_tables(connection, product_enrollment_id)
            self._collect_artifacts(connection, row, product_enrollment_id)
            self._expand_runtime_artifacts(connection)
            external = connection.execute(
                text(
                    """
                    SELECT artifact.artifact_type,dependency.artifact_id
                      FROM lineage.artifact_dependency dependency
                      JOIN lineage.artifact artifact
                        ON artifact.artifact_id=dependency.artifact_id
                     WHERE dependency.depends_on_artifact_id IN (
                           SELECT artifact_id FROM product_purge_artifact)
                       AND dependency.artifact_id NOT IN (
                           SELECT artifact_id FROM product_purge_artifact)
                     ORDER BY artifact.artifact_type,dependency.artifact_id
                     LIMIT 1
                    """
                )
            ).mappings().one_or_none()
            if external is not None:
                raise ProductDeletionConflict(
                    "Product history has an external dependent Artifact: "
                    f"{external['artifact_type']} {external['artifact_id']}"
                )

            deleted_rows = self._delete_business_rows(
                connection,
                product_enrollment_id=product_enrollment_id,
                execution_version_id=row["execution_version_id"],
                qualification_version_id=row["qualification_version_id"],
                monitoring_policy_version_id=row["monitoring_policy_version_id"],
                decision_schedule_version_id=row["decision_schedule_version_id"],
                product_definition_id=row["product_definition_id"],
            )
            deleted_rows += self._delete_runtime_payload_rows(
                connection, product_enrollment_id=product_enrollment_id
            )
            deleted_artifacts = self._delete_artifacts(connection)
        self.drain_pending_payload_deletions(product_enrollment_id)
        return ProductDeletion(
            product_enrollment_id=product_enrollment_id,
            product_key=str(row["product_key"]),
            execution_version_number=int(row["version_number"]),
            deleted_business_rows=deleted_rows,
            deleted_artifacts=deleted_artifacts,
        )

    @staticmethod
    def _prepare_identity_tables(connection: Connection, enrollment_id: uuid.UUID) -> None:
        execute = connection.execute
        execute(text("CREATE TEMP TABLE product_purge_input(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_runtime(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_stage(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_decision(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_monitor(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_recommendation(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_work(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(
            text(
                "INSERT INTO product_purge_input SELECT product_input_snapshot_id "
                "FROM product.v022_product_input_snapshot "
                "WHERE product_enrollment_id=:enrollment"
            ),
            {"enrollment": enrollment_id},
        )
        execute(
            text(
                "INSERT INTO product_purge_runtime SELECT product_runtime_execution_id "
                "FROM product.v022_product_runtime_execution "
                "WHERE product_input_snapshot_id IN (SELECT id FROM product_purge_input)"
            )
        )
        execute(
            text(
                "INSERT INTO product_purge_stage SELECT product_runtime_stage_id "
                "FROM product.v022_product_runtime_stage "
                "WHERE product_runtime_execution_id IN (SELECT id FROM product_purge_runtime)"
            )
        )
        execute(
            text(
                "INSERT INTO product_purge_decision SELECT product_decision_id "
                "FROM product.v022_product_decision WHERE product_enrollment_id=:enrollment"
            ),
            {"enrollment": enrollment_id},
        )
        execute(
            text(
                "INSERT INTO product_purge_monitor SELECT oos_monitoring_snapshot_id "
                "FROM product.v022_oos_monitoring_snapshot "
                "WHERE product_enrollment_id=:enrollment"
            ),
            {"enrollment": enrollment_id},
        )
        execute(
            text(
                "INSERT INTO product_purge_recommendation SELECT product_recommendation_id "
                "FROM product.v023_product_recommendation "
                "WHERE product_enrollment_id=:enrollment"
            ),
            {"enrollment": enrollment_id},
        )
        execute(
            text(
                "INSERT INTO product_purge_work SELECT recommendation_work_item_id "
                "FROM product.v023_recommendation_work_item "
                "WHERE product_enrollment_id=:enrollment"
            ),
            {"enrollment": enrollment_id},
        )

    @staticmethod
    def _collect_artifacts(
        connection: Connection, row: RowMapping, enrollment_id: uuid.UUID
    ) -> None:
        execute = connection.execute
        execute(
            text(
                "CREATE TEMP TABLE product_purge_artifact(artifact_id uuid PRIMARY KEY) "
                "ON COMMIT DROP"
            )
        )
        statements = (
            "SELECT artifact_id FROM product.v022_product_enrollment WHERE product_enrollment_id=:enrollment",
            "SELECT artifact_id FROM product.v022_enrollment_lifecycle_event WHERE product_enrollment_id=:enrollment",
            "SELECT artifact_id FROM product.v022_oos_monitoring_snapshot WHERE oos_monitoring_snapshot_id IN (SELECT id FROM product_purge_monitor)",
            "SELECT artifact_id FROM product.v022_product_decision WHERE product_decision_id IN (SELECT id FROM product_purge_decision)",
            "SELECT artifact_id FROM product.v022_product_input_snapshot WHERE product_input_snapshot_id IN (SELECT id FROM product_purge_input)",
            "SELECT artifact_id FROM product.v022_product_runtime_execution WHERE product_runtime_execution_id IN (SELECT id FROM product_purge_runtime)",
            "SELECT artifact_id FROM product.v022_product_runtime_stage WHERE product_runtime_stage_id IN (SELECT id FROM product_purge_stage)",
            "SELECT artifact_id FROM product.v023_product_recommendation WHERE product_recommendation_id IN (SELECT id FROM product_purge_recommendation)",
            "SELECT artifact_id FROM product.v022_product_ensemble_state WHERE execution_version_id=:execution",
            "SELECT artifact_id FROM product.v022_product_data_disclosure WHERE execution_version_id=:execution",
            "SELECT artifact_id FROM product.v022_execution_version WHERE execution_version_id=:execution",
        )
        parameters = {
            "enrollment": enrollment_id,
            "execution": row["execution_version_id"],
            "qualification": row["qualification_version_id"],
            "monitoring": row["monitoring_policy_version_id"],
            "schedule": row["decision_schedule_version_id"],
        }
        for statement in statements:
            execute(
                text(
                    "INSERT INTO product_purge_artifact "
                    + statement
                    + " ON CONFLICT DO NOTHING"
                ),
                parameters,
            )
        shared_version_artifacts = (
            (
                "product.v022_qualification_version",
                "qualification_version_id",
                row["qualification_version_id"],
            ),
            (
                "product.v022_monitoring_policy_version",
                "monitoring_policy_version_id",
                row["monitoring_policy_version_id"],
            ),
        )
        for table_name, identity_column, identity in shared_version_artifacts:
            other_enrollment_count = execute(
                text(
                    f"SELECT count(*) FROM product.v022_product_enrollment "
                    f"WHERE {identity_column}=:identity "
                    "AND product_enrollment_id<>:enrollment"
                ),
                {"identity": identity, "enrollment": enrollment_id},
            ).scalar_one()
            if int(other_enrollment_count) == 0:
                execute(
                    text(
                        "INSERT INTO product_purge_artifact SELECT artifact_id "
                        f"FROM {table_name} WHERE {identity_column}=:identity "
                        "ON CONFLICT DO NOTHING"
                    ),
                    {"identity": identity},
                )
        other_schedule_enrollment_count = execute(
            text(
                "SELECT count(*) FROM product.v022_product_enrollment "
                "WHERE decision_schedule_version_id=:schedule "
                "AND product_enrollment_id<>:enrollment"
            ),
            {"schedule": row["decision_schedule_version_id"], "enrollment": enrollment_id},
        ).scalar_one()
        if int(other_schedule_enrollment_count) == 0:
            execute(
                text(
                    "INSERT INTO product_purge_artifact SELECT artifact_id "
                    "FROM product.v022_decision_schedule_version "
                    "WHERE decision_schedule_version_id=:schedule ON CONFLICT DO NOTHING"
                ),
                {"schedule": row["decision_schedule_version_id"]},
            )
        remaining_versions = execute(
            text(
                "SELECT count(*) FROM product.v022_execution_version "
                "WHERE product_definition_id=:definition AND execution_version_id<>:execution"
            ),
            {
                "definition": row["product_definition_id"],
                "execution": row["execution_version_id"],
            },
        ).scalar_one()
        if int(remaining_versions) == 0:
            execute(
                text(
                    "INSERT INTO product_purge_artifact SELECT artifact_id "
                    "FROM product.v022_product_definition "
                    "WHERE product_definition_id=:definition ON CONFLICT DO NOTHING"
                ),
                {"definition": row["product_definition_id"]},
            )

    @staticmethod
    def _expand_runtime_artifacts(connection: Connection) -> None:
        """Adopt only the known Product-runtime descendants of owned Artifacts."""

        while True:
            result = connection.execute(
                text(
                    """
                    INSERT INTO product_purge_artifact(artifact_id)
                    SELECT dependency.artifact_id
                      FROM lineage.artifact_dependency dependency
                      JOIN lineage.artifact artifact
                        ON artifact.artifact_id=dependency.artifact_id
                     WHERE dependency.depends_on_artifact_id IN (
                           SELECT artifact_id FROM product_purge_artifact)
                       AND artifact.artifact_type IN (
                           'v022_node_run','v022_node_output_bundle',
                           'v022_payload_manifest')
                    ON CONFLICT DO NOTHING
                    """
                )
            )
            if int(result.rowcount or 0) == 0:
                break

        execute = connection.execute
        execute(text("CREATE TEMP TABLE product_purge_node_run(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_bundle(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_manifest(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_graph_run(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_graph_work(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_partition(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(text("CREATE TEMP TABLE product_purge_object(id uuid PRIMARY KEY) ON COMMIT DROP"))
        execute(
            text(
                "INSERT INTO product_purge_node_run SELECT node_run_id FROM processing.node_run "
                "WHERE artifact_id IN (SELECT artifact_id FROM product_purge_artifact)"
            )
        )
        execute(
            text(
                "INSERT INTO product_purge_bundle SELECT node_output_bundle_id "
                "FROM processing.node_output_bundle WHERE artifact_id IN "
                "(SELECT artifact_id FROM product_purge_artifact)"
            )
        )
        execute(
            text(
                "INSERT INTO product_purge_manifest SELECT payload_manifest_id "
                "FROM data.payload_manifest WHERE artifact_id IN "
                "(SELECT artifact_id FROM product_purge_artifact)"
            )
        )
        execute(
            text(
                "INSERT INTO product_purge_graph_run SELECT DISTINCT graph_run_id "
                "FROM processing.graph_run_node_binding WHERE node_run_id IN "
                "(SELECT id FROM product_purge_node_run)"
            )
        )
        execute(
            text(
                "INSERT INTO product_purge_graph_work SELECT DISTINCT graph_work_item_id "
                "FROM processing.graph_run_node_binding WHERE node_run_id IN "
                "(SELECT id FROM product_purge_node_run)"
            )
        )
        execute(
            text(
                "INSERT INTO product_purge_partition SELECT DISTINCT payload_partition_id "
                "FROM data.payload_manifest_partition WHERE payload_manifest_id IN "
                "(SELECT id FROM product_purge_manifest) AND NOT EXISTS ("
                "SELECT 1 FROM data.payload_manifest_partition other WHERE "
                "other.payload_partition_id=data.payload_manifest_partition.payload_partition_id "
                "AND other.payload_manifest_id NOT IN (SELECT id FROM product_purge_manifest))"
            )
        )
        execute(
            text(
                "INSERT INTO product_purge_object SELECT DISTINCT payload_object_id "
                "FROM data.payload_partition WHERE payload_partition_id IN "
                "(SELECT id FROM product_purge_partition) AND NOT EXISTS ("
                "SELECT 1 FROM data.payload_partition other WHERE "
                "other.payload_object_id=data.payload_partition.payload_object_id "
                "AND other.payload_partition_id NOT IN (SELECT id FROM product_purge_partition))"
            )
        )
        execute(
            text(
                "CREATE TEMP TABLE product_purge_row_allowlist("
                "schema_name text NOT NULL,table_name text NOT NULL,"
                "row_fingerprint text NOT NULL,row_document jsonb NOT NULL,"
                "PRIMARY KEY(schema_name,table_name,row_fingerprint)) ON COMMIT DROP"
            )
        )

    @staticmethod
    def _delete_business_rows(
        connection: Connection,
        *,
        product_enrollment_id: uuid.UUID,
        execution_version_id: uuid.UUID,
        qualification_version_id: uuid.UUID,
        monitoring_policy_version_id: uuid.UUID,
        decision_schedule_version_id: uuid.UUID,
        product_definition_id: uuid.UUID,
    ) -> int:
        execute = connection.execute
        ProductDeletionService._allow_rows(
            connection,
            schema_name="data",
            table_name="v022_product_input_payload_binding",
            predicate="product_input_snapshot_id IN (SELECT id FROM product_purge_input)",
        )
        statements = (
            "DELETE FROM workspace.v022_command_result WHERE response_document->>'product_enrollment_id'=:enrollment_text OR response_document->>'enrollment_id'=:enrollment_text OR response_document->>'execution_version_id'=:execution_text",
            "DELETE FROM product.v023_recommendation_attempt WHERE recommendation_work_item_id IN (SELECT id FROM product_purge_work)",
            "DELETE FROM product.v023_recommendation_head_activation WHERE product_enrollment_id=:enrollment",
            "DELETE FROM product.v023_product_recommendation_member WHERE product_recommendation_id IN (SELECT id FROM product_purge_recommendation)",
            "DELETE FROM product.v023_recommendation_work_item WHERE recommendation_work_item_id IN (SELECT id FROM product_purge_work)",
            "DELETE FROM product.v023_product_recommendation WHERE product_recommendation_id IN (SELECT id FROM product_purge_recommendation)",
            "DELETE FROM product.v022_oos_monitoring_snapshot_decision WHERE oos_monitoring_snapshot_id IN (SELECT id FROM product_purge_monitor) OR product_decision_id IN (SELECT id FROM product_purge_decision)",
            "DELETE FROM product.v022_oos_monitoring_snapshot WHERE oos_monitoring_snapshot_id IN (SELECT id FROM product_purge_monitor)",
            "DELETE FROM product.v022_product_decision_runtime_binding WHERE product_decision_id IN (SELECT id FROM product_purge_decision)",
            "DELETE FROM product.v022_product_decision WHERE product_decision_id IN (SELECT id FROM product_purge_decision)",
            "DELETE FROM product.v022_product_runtime_stage_input WHERE product_runtime_stage_id IN (SELECT id FROM product_purge_stage)",
            "DELETE FROM product.v022_product_runtime_stage WHERE product_runtime_stage_id IN (SELECT id FROM product_purge_stage)",
            "DELETE FROM product.v022_product_runtime_execution WHERE product_runtime_execution_id IN (SELECT id FROM product_purge_runtime)",
            "DELETE FROM data.v022_product_input_payload_binding WHERE product_input_snapshot_id IN (SELECT id FROM product_purge_input)",
            "DELETE FROM product.v022_product_input_member WHERE product_input_snapshot_id IN (SELECT id FROM product_purge_input)",
            "DELETE FROM product.v022_product_input_snapshot WHERE product_input_snapshot_id IN (SELECT id FROM product_purge_input)",
            "DELETE FROM product.v022_product_ensemble_state_member WHERE product_ensemble_state_id IN (SELECT product_ensemble_state_id FROM product.v022_product_ensemble_state WHERE execution_version_id=:execution)",
            "DELETE FROM product.v022_product_ensemble_state WHERE execution_version_id=:execution",
            "DELETE FROM product.v022_product_data_disclosure WHERE execution_version_id=:execution",
            "DELETE FROM product.v022_enrollment_lifecycle_event WHERE product_enrollment_id=:enrollment",
            "DELETE FROM product.v022_product_enrollment WHERE product_enrollment_id=:enrollment",
            "DELETE FROM product.v022_decision_schedule_session WHERE decision_schedule_version_id=:schedule AND NOT EXISTS (SELECT 1 FROM product.v022_product_enrollment WHERE decision_schedule_version_id=:schedule)",
            "DELETE FROM product.v022_decision_schedule_version WHERE decision_schedule_version_id=:schedule AND NOT EXISTS (SELECT 1 FROM product.v022_product_enrollment WHERE decision_schedule_version_id=:schedule)",
            "DELETE FROM product.v022_qualification_version WHERE qualification_version_id=:qualification AND NOT EXISTS (SELECT 1 FROM product.v022_product_enrollment WHERE qualification_version_id=:qualification)",
            "DELETE FROM product.v022_monitoring_policy_version WHERE monitoring_policy_version_id=:monitoring AND NOT EXISTS (SELECT 1 FROM product.v022_product_enrollment WHERE monitoring_policy_version_id=:monitoring)",
            "DELETE FROM product.v022_execution_version WHERE execution_version_id=:execution",
            "DELETE FROM product.v022_product_definition WHERE product_definition_id=:definition AND NOT EXISTS (SELECT 1 FROM product.v022_execution_version WHERE product_definition_id=:definition)",
        )
        parameters = {
            "enrollment": product_enrollment_id,
            "execution": execution_version_id,
            "qualification": qualification_version_id,
            "monitoring": monitoring_policy_version_id,
            "schedule": decision_schedule_version_id,
            "definition": product_definition_id,
            "enrollment_text": str(product_enrollment_id),
            "execution_text": str(execution_version_id),
        }
        deleted = 0
        for statement in statements:
            result = execute(text(statement), parameters)
            deleted += max(int(result.rowcount or 0), 0)
        return deleted

    @staticmethod
    def _allow_rows(
        connection: Connection,
        *,
        schema_name: str,
        table_name: str,
        predicate: str,
    ) -> None:
        connection.execute(
            text(
                "INSERT INTO product_purge_row_allowlist("
                "schema_name,table_name,row_fingerprint,row_document) "
                f"SELECT '{schema_name}','{table_name}',md5(to_jsonb(source)::text),"
                f"to_jsonb(source) FROM {schema_name}.{table_name} source WHERE {predicate} "
                "ON CONFLICT DO NOTHING"
            )
        )

    def _delete_runtime_payload_rows(
        self,
        connection: Connection,
        *,
        product_enrollment_id: uuid.UUID,
    ) -> int:
        external_binding = connection.scalar(
            text(
                "SELECT 1 FROM processing.graph_run_node_binding WHERE graph_run_id IN "
                "(SELECT id FROM product_purge_graph_run) AND node_run_id NOT IN "
                "(SELECT id FROM product_purge_node_run) LIMIT 1"
            )
        )
        if external_binding is not None:
            raise ProductDeletionConflict(
                "Product runtime Graph Run is shared by an external Node Run"
            )

        protected_rows = (
            (
                "processing",
                "v023_node_execution_attempt",
                "node_run_id IN (SELECT id FROM product_purge_node_run)",
            ),
            (
                "processing",
                "node_output_bundle_member",
                "node_output_bundle_id IN (SELECT id FROM product_purge_bundle)",
            ),
            (
                "processing",
                "node_output_bundle",
                "node_output_bundle_id IN (SELECT id FROM product_purge_bundle)",
            ),
            (
                "data",
                "payload_quality_summary",
                "payload_manifest_id IN (SELECT id FROM product_purge_manifest)",
            ),
            (
                "data",
                "payload_manifest_partition",
                "payload_manifest_id IN (SELECT id FROM product_purge_manifest)",
            ),
            (
                "data",
                "payload_manifest",
                "payload_manifest_id IN (SELECT id FROM product_purge_manifest)",
            ),
            (
                "data",
                "payload_partition",
                "payload_partition_id IN (SELECT id FROM product_purge_partition)",
            ),
        )
        for schema_name, table_name, predicate in protected_rows:
            self._allow_rows(
                connection,
                schema_name=schema_name,
                table_name=table_name,
                predicate=predicate,
            )

        object_rows = tuple(
            connection.execute(
                text(
                    "SELECT payload_object_id,object_content_hash,storage_uri,byte_size "
                    "FROM data.payload_object WHERE payload_object_id IN "
                    "(SELECT id FROM product_purge_object) ORDER BY payload_object_id"
                )
            ).mappings()
        )
        for object_row in object_rows:
            outbox_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                "style-rotation:product-payload-delete:"
                f"{product_enrollment_id}:{object_row['payload_object_id']}",
            )
            connection.execute(
                text(
                    "INSERT INTO ops.v023_product_payload_deletion_outbox("
                    "product_payload_deletion_outbox_id,product_enrollment_id,"
                    "payload_object_id,object_content_hash,storage_uri,byte_size) "
                    "VALUES (:outbox,:enrollment,:object,:hash,:uri,:size) "
                    "ON CONFLICT (product_enrollment_id,payload_object_id) DO NOTHING"
                ),
                {
                    "outbox": outbox_id,
                    "enrollment": product_enrollment_id,
                    "object": object_row["payload_object_id"],
                    "hash": object_row["object_content_hash"],
                    "uri": object_row["storage_uri"],
                    "size": object_row["byte_size"],
                },
            )

        statements = (
            "DELETE FROM processing.graph_run_node_binding WHERE node_run_id IN (SELECT id FROM product_purge_node_run)",
            "DELETE FROM processing.v023_node_execution_attempt WHERE node_run_id IN (SELECT id FROM product_purge_node_run)",
            "DELETE FROM processing.node_run_cache_entry WHERE node_run_id IN (SELECT id FROM product_purge_node_run)",
            "DELETE FROM processing.node_checkpoint WHERE node_run_id IN (SELECT id FROM product_purge_node_run)",
            "DELETE FROM processing.node_output_bundle_member WHERE node_output_bundle_id IN (SELECT id FROM product_purge_bundle)",
            "DELETE FROM processing.node_output_bundle WHERE node_output_bundle_id IN (SELECT id FROM product_purge_bundle)",
            "DELETE FROM processing.node_run_output WHERE node_run_id IN (SELECT id FROM product_purge_node_run)",
            "DELETE FROM processing.node_run_input WHERE node_run_id IN (SELECT id FROM product_purge_node_run)",
            "DELETE FROM processing.node_run_partition WHERE node_run_id IN (SELECT id FROM product_purge_node_run)",
            "DELETE FROM data.payload_quality_summary WHERE payload_manifest_id IN (SELECT id FROM product_purge_manifest)",
            "DELETE FROM data.payload_manifest_partition WHERE payload_manifest_id IN (SELECT id FROM product_purge_manifest)",
            "DELETE FROM data.payload_manifest WHERE payload_manifest_id IN (SELECT id FROM product_purge_manifest)",
            "DELETE FROM data.payload_partition WHERE payload_partition_id IN (SELECT id FROM product_purge_partition)",
            "DELETE FROM data.payload_object WHERE payload_object_id IN (SELECT id FROM product_purge_object)",
            "DELETE FROM processing.node_run WHERE node_run_id IN (SELECT id FROM product_purge_node_run)",
            "DELETE FROM workspace.v022_graph_work_item WHERE graph_work_item_id IN (SELECT id FROM product_purge_graph_work)",
            "DELETE FROM workspace.v022_graph_run WHERE graph_run_id IN (SELECT id FROM product_purge_graph_run)",
        )
        deleted = 0
        for statement in statements:
            result = connection.execute(text(statement))
            deleted += max(int(result.rowcount or 0), 0)
        return deleted

    def drain_pending_payload_deletions(
        self, product_enrollment_id: uuid.UUID | None = None
    ) -> None:
        """Retry exact post-commit byte evictions recorded by Product purges."""

        if self._object_store is None:
            return
        scope_sql = (
            ""
            if product_enrollment_id is None
            else "WHERE product_enrollment_id=:enrollment "
        )
        with self._engine.connect() as connection:
            rows = tuple(
                connection.execute(
                    text(
                        "SELECT product_payload_deletion_outbox_id,object_content_hash,"
                        "storage_uri,byte_size FROM ops.v023_product_payload_deletion_outbox "
                        + scope_sql
                        + ("AND " if scope_sql else "WHERE ")
                        + "status IN ('pending','failed','completed') "
                        "ORDER BY created_at,product_payload_deletion_outbox_id"
                    ),
                    (
                        {"enrollment": product_enrollment_id}
                        if product_enrollment_id is not None
                        else {}
                    ),
                ).mappings()
            )
        for row in rows:
            try:
                self._object_store.evict(
                    str(row["storage_uri"]),
                    expected_content_hash=str(row["object_content_hash"]),
                    expected_byte_size=int(row["byte_size"]),
                )
            except Exception as error:
                with self._engine.begin() as connection:
                    connection.execute(
                        text(
                            "UPDATE ops.v023_product_payload_deletion_outbox SET "
                            "status='failed',attempt_count=attempt_count+1,last_error=:error,"
                            "completed_at=NULL WHERE product_payload_deletion_outbox_id=:outbox"
                        ),
                        {"outbox": row["product_payload_deletion_outbox_id"], "error": str(error)[:2000]},
                    )
            else:
                with self._engine.begin() as connection:
                    # The outbox is a retry mechanism, not retained Product history.
                    # evict() treats an already-missing object as success, so only
                    # after exact URI/hash/size verification (or idempotent absence)
                    # may the durable work row itself be physically removed.
                    connection.execute(
                        text(
                            "DELETE FROM ops.v023_product_payload_deletion_outbox "
                            "WHERE product_payload_deletion_outbox_id=:outbox"
                        ),
                        {"outbox": row["product_payload_deletion_outbox_id"]},
                    )

    @staticmethod
    def _delete_artifacts(connection: Connection) -> int:
        execute = connection.execute
        execute(
            text(
                "DELETE FROM lineage.artifact_dependency WHERE artifact_id IN "
                "(SELECT artifact_id FROM product_purge_artifact) OR "
                "depends_on_artifact_id IN (SELECT artifact_id FROM product_purge_artifact)"
            )
        )
        execute(
            text(
                "DELETE FROM lineage.artifact_invalidation WHERE artifact_id IN "
                "(SELECT artifact_id FROM product_purge_artifact) OR "
                "replacement_artifact_id IN (SELECT artifact_id FROM product_purge_artifact)"
            )
        )
        execute(
            text(
                "DELETE FROM lineage.artifact_status_event WHERE artifact_id IN "
                "(SELECT artifact_id FROM product_purge_artifact)"
            )
        )
        execute(
            text(
                "DELETE FROM lineage.lineage_manifest WHERE root_artifact_id IN "
                "(SELECT artifact_id FROM product_purge_artifact)"
            )
        )
        result = execute(
            text(
                "DELETE FROM lineage.artifact WHERE artifact_id IN "
                "(SELECT artifact_id FROM product_purge_artifact)"
            )
        )
        return max(int(result.rowcount or 0), 0)
