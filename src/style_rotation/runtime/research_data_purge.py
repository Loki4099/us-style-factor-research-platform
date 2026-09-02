# ruff: noqa: E501
from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.config.current_release import current_release_manifest
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.runtime.runtime_reconciler import RuntimeReconciler


@dataclass(frozen=True, slots=True)
class ResearchDataPurgeInspection:
    canonical_draft_id: uuid.UUID
    canonical_revision: int
    canonical_round_id: uuid.UUID
    candidate_round_ids: tuple[uuid.UUID, ...]
    product_preimage: tuple[dict[str, Any], ...]
    table_counts: dict[str, int]
    schema_fingerprint: str
    blockers: tuple[str, ...]
    fingerprint: str


class ResearchDataPurgeService:
    """Inspect and physically purge the exact obsolete Research closure."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @contextmanager
    def _connection(self, existing: Connection | None) -> Iterator[Connection]:
        if existing is not None:
            yield existing
            return
        with self._engine.connect() as connection:
            yield connection

    @contextmanager
    def _transaction(self, existing: Connection | None) -> Iterator[Connection]:
        if existing is not None:
            yield existing
            return
        with self._engine.begin() as connection:
            yield connection

    # A Graph Run is purgeable when an obsolete Research Suite exclusively owns
    # it, or when it is terminal and every known owner/reference is absent.
    # Active ownerless runs remain a reconciliation error and are never purged.
    PURGE_GRAPH_RUN_SELECTION_SQL = (
        "SELECT DISTINCT old_binding.graph_run_id "
        "FROM experiment.v022_research_suite_graph_run_binding old_binding "
        "JOIN purge_suite old_suite "
        "ON old_suite.research_suite_id=old_binding.research_suite_id "
        "WHERE NOT EXISTS ("
        "SELECT 1 FROM experiment.v022_research_suite_graph_run_binding keep_binding "
        "WHERE keep_binding.graph_run_id=old_binding.graph_run_id "
        "AND NOT EXISTS (SELECT 1 FROM purge_suite candidate "
        "WHERE candidate.research_suite_id=keep_binding.research_suite_id)) "
        "AND NOT EXISTS (SELECT 1 FROM processing.layer_export_request export "
        "WHERE export.graph_run_id=old_binding.graph_run_id) "
        "UNION SELECT run.graph_run_id FROM workspace.v022_graph_run run "
        "WHERE run.status IN ('completed','failed','cancelled','invalidated') "
        "AND NOT EXISTS (SELECT 1 FROM aggregation.graph_run_aggregation_binding ref WHERE ref.graph_run_id=run.graph_run_id) "
        "AND NOT EXISTS (SELECT 1 FROM defense.v022_defense_run ref WHERE ref.graph_run_id=run.graph_run_id) "
        "AND NOT EXISTS (SELECT 1 FROM experiment.v022_research_suite_graph_run_binding ref WHERE ref.graph_run_id=run.graph_run_id) "
        "AND NOT EXISTS (SELECT 1 FROM experiment.v022_suite_runtime_plan ref WHERE ref.graph_run_id=run.graph_run_id) "
        "AND NOT EXISTS (SELECT 1 FROM processing.graph_run_node_binding ref WHERE ref.graph_run_id=run.graph_run_id) "
        "AND NOT EXISTS (SELECT 1 FROM processing.layer_export_request ref WHERE ref.graph_run_id=run.graph_run_id) "
        "AND NOT EXISTS (SELECT 1 FROM strategy.v022_sleeve_merge_runtime ref WHERE ref.graph_run_id=run.graph_run_id) "
        "AND NOT EXISTS (SELECT 1 FROM strategy.v022_strategy_target_runtime ref WHERE ref.graph_run_id=run.graph_run_id) "
        "AND NOT EXISTS (SELECT 1 FROM workspace.v022_graph_work_consumer ref WHERE ref.graph_run_id=run.graph_run_id)"
    )

    def inspect(
        self, *, connection: Connection | None = None
    ) -> ResearchDataPurgeInspection:
        release = current_release_manifest()
        draft_key = (
            "browser_"
            + release.workspace_compatibility_epoch.replace(".", "_")
            + "_current"
        )
        with self._connection(connection) as connection:
            canonical_rows = tuple(
                connection.execute(
                    text(
                        """
                        SELECT draft.graph_draft_id,draft.current_revision,
                               round.research_round_id
                          FROM workspace.v022_graph_draft draft
                          JOIN workspace.v022_graph_draft_revision_round binding
                            ON binding.graph_draft_id=draft.graph_draft_id
                           AND binding.revision=draft.current_revision
                          JOIN workspace.v022_research_round round
                            ON round.research_round_id=binding.research_round_id
                           AND round.root_graph_draft_id=draft.graph_draft_id
                           AND round.status='active'
                         WHERE draft.draft_key=:draft_key
                        """
                    ),
                    {"draft_key": draft_key},
                ).mappings()
            )
            if len(canonical_rows) != 1:
                raise RuntimeError("research_purge_canonical_round_not_unique")
            canonical = canonical_rows[0]
            candidate_round_ids = tuple(
                connection.execute(
                    text(
                        "SELECT research_round_id FROM workspace.v022_research_round "
                        "WHERE research_round_id<>:canonical ORDER BY research_round_id"
                    ),
                    {"canonical": canonical["research_round_id"]},
                ).scalars()
            )
            product_preimage = tuple(
                dict(row)
                for row in connection.execute(
                    text(
                        """
                        SELECT enrollment.product_enrollment_id,
                               enrollment.enrollment_fingerprint,
                               execution.execution_version_id,
                               execution.execution_fingerprint,
                               execution.configuration_snapshot_id,
                               execution.promotion_result_evidence_snapshot_id,
                               head.recommendation_head_activation_id,
                               head.activation_fingerprint,
                               recommendation.product_recommendation_id,
                               recommendation.recommendation_fingerprint
                          FROM product.v022_product_enrollment enrollment
                          JOIN product.v022_execution_version execution
                            ON execution.execution_version_id=enrollment.execution_version_id
                          LEFT JOIN LATERAL (
                            SELECT activation.recommendation_head_activation_id,
                                   activation.product_recommendation_id,
                                   activation.activation_fingerprint
                              FROM product.v023_recommendation_head_activation activation
                             WHERE activation.product_enrollment_id=
                                   enrollment.product_enrollment_id
                             ORDER BY activation.sequence_number DESC,
                                      activation.created_at DESC
                             LIMIT 1
                          ) head ON true
                          LEFT JOIN product.v023_product_recommendation recommendation
                            ON recommendation.product_recommendation_id=
                               head.product_recommendation_id
                         ORDER BY enrollment.product_enrollment_id
                        """
                    )
                ).mappings()
            )
            tables = (
                "workspace.v022_research_round",
                "workspace.v022_graph_draft_revision_round",
                "experiment.v022_suite_launch_batch_round",
                "experiment.v022_ranking_cohort_release_round",
                "experiment.v023_suite_ranking_finalization",
                "experiment.v023_suite_materialization_binding",
                "workspace.v023_graph_factor_materialization_binding",
                "workspace.v023_graph_signal_materialization_binding",
                "aggregation.v023_trainable_fold_checkpoint",
                "ops.v022_research_round_artifact",
                "ops.v022_research_round_gc_plan",
                "ops.v022_research_round_gc_tombstone",
            )
            table_counts = {
                table: int(connection.scalar(text(f"SELECT count(*) FROM {table}")))
                for table in tables
            }
            alembic_head = str(connection.scalar(text("SELECT version_num FROM alembic_version")))
            schema_rows = tuple(
                connection.execute(
                    text(
                        """
                        SELECT namespace.nspname AS schema_name,relation.relname,
                               constraint_row.conname,
                               pg_get_constraintdef(constraint_row.oid) AS definition
                          FROM pg_constraint constraint_row
                          JOIN pg_class relation
                            ON relation.oid=constraint_row.conrelid
                          JOIN pg_namespace namespace
                            ON namespace.oid=relation.relnamespace
                         WHERE constraint_row.contype='f'
                           AND namespace.nspname IN
                               ('workspace','experiment','aggregation','strategy',
                                'defense','product','ops','data','lineage')
                         ORDER BY 1,2,3
                        """
                    )
                ).mappings()
            )
            trigger_rows = tuple(
                connection.execute(
                    text(
                        """
                        SELECT event_object_schema,event_object_table,trigger_name,
                               action_timing,event_manipulation,action_statement
                          FROM information_schema.triggers
                         WHERE event_object_schema IN
                               ('workspace','experiment','aggregation','strategy',
                                'defense','product','ops','data','lineage')
                         ORDER BY 1,2,3,5
                        """
                    )
                ).mappings()
            )
            schema_fingerprint = sha256_hexdigest(
                {
                    "foreign_keys": [dict(row) for row in schema_rows],
                    "triggers": [dict(row) for row in trigger_rows],
                }
            )
            live_graph = int(
                connection.scalar(
                    text(
                        """
                        WITH old_round AS (
                          SELECT research_round_id
                            FROM workspace.v022_research_round
                           WHERE research_round_id<>:canonical
                        ), old_batch AS (
                          SELECT DISTINCT binding.suite_launch_batch_id
                            FROM experiment.v022_suite_launch_batch_round binding
                            JOIN old_round USING (research_round_id)
                        ), old_suite AS (
                          SELECT DISTINCT child.research_suite_id
                            FROM experiment.v022_suite_launch_batch_child child
                            JOIN old_batch USING (suite_launch_batch_id)
                           WHERE NOT EXISTS (
                             SELECT 1
                               FROM experiment.v022_suite_launch_batch_child keep_child
                               JOIN experiment.v022_suite_launch_batch_round keep_round
                                 USING (suite_launch_batch_id)
                              WHERE keep_child.research_suite_id=child.research_suite_id
                                AND keep_round.research_round_id=:canonical
                           )
                        ), old_run AS (
                          SELECT DISTINCT old_binding.graph_run_id
                            FROM experiment.v022_research_suite_graph_run_binding old_binding
                            JOIN old_suite
                              ON old_suite.research_suite_id=old_binding.research_suite_id
                           WHERE NOT EXISTS (
                             SELECT 1
                               FROM experiment.v022_research_suite_graph_run_binding keep_binding
                              WHERE keep_binding.graph_run_id=old_binding.graph_run_id
                                AND NOT EXISTS (
                                  SELECT 1 FROM old_suite candidate
                                   WHERE candidate.research_suite_id=
                                         keep_binding.research_suite_id
                                )
                           )
                        )
                        SELECT count(*)
                          FROM workspace.v022_graph_work_item work
                         WHERE work.status='running'
                           AND work.lease_expires_at>now()
                           AND EXISTS (
                             SELECT 1
                               FROM workspace.v022_graph_work_consumer consumer
                               JOIN old_run USING (graph_run_id)
                              WHERE consumer.graph_work_item_id=
                                    work.graph_work_item_id
                           )
                        """
                    ),
                    {"canonical": canonical["research_round_id"]},
                )
            )
            orphan_live_graph = int(
                connection.scalar(
                    text(
                        """
                        SELECT count(*)
                          FROM workspace.v022_graph_work_item work
                         WHERE work.status='running'
                           AND work.lease_expires_at>now()
                           AND EXISTS (
                             SELECT 1
                               FROM workspace.v022_graph_work_consumer consumer
                               JOIN experiment.v022_research_suite_graph_run_binding binding
                                 USING (graph_run_id)
                              WHERE consumer.graph_work_item_id=work.graph_work_item_id
                                AND NOT EXISTS (
                                  SELECT 1
                                    FROM experiment.v022_suite_launch_batch_child child
                                   WHERE child.research_suite_id=binding.research_suite_id
                                )
                           )
                        """
                    )
                )
            )
        blockers = tuple(
            code
            for code, active in (
                ("live_research_graph_lease", live_graph),
                ("live_orphan_suite_graph_lease", orphan_live_graph),
            )
            if active
        )
        semantic = {
            "alembic_head": alembic_head,
            "release_fingerprint": release.fingerprint,
            "canonical_draft_id": str(canonical["graph_draft_id"]),
            "canonical_revision": int(canonical["current_revision"]),
            "canonical_round_id": str(canonical["research_round_id"]),
            "candidate_round_ids": tuple(map(str, candidate_round_ids)),
            "product_preimage": product_preimage,
            "table_counts": table_counts,
            "schema_fingerprint": schema_fingerprint,
            "blockers": blockers,
        }
        return ResearchDataPurgeInspection(
            canonical["graph_draft_id"],
            int(canonical["current_revision"]),
            canonical["research_round_id"],
            candidate_round_ids,
            product_preimage,
            table_counts,
            schema_fingerprint,
            blockers,
            sha256_hexdigest(semantic),
        )

    @staticmethod
    def _allow_and_delete(
        connection: Connection,
        table: str,
        predicate: str,
        parameters: dict[str, Any] | None = None,
    ) -> int:
        schema_name, table_name = table.split(".", 1)
        values = parameters or {}
        connection.execute(
            text(
                "INSERT INTO pg_temp.research_purge_row_allowlist "
                "(schema_name,table_name,row_fingerprint,row_document) "
                f"SELECT :_schema,:_table,md5(to_jsonb(target)::text),"
                f"to_jsonb(target) FROM {table} target "
                f"WHERE {predicate}"
            ),
            {**values, "_schema": schema_name, "_table": table_name},
        )
        result = connection.execute(
            text(f"DELETE FROM {table} target WHERE {predicate}"),
            values,
        )
        return int(result.rowcount or 0)

    def execute(
        self,
        inspection: ResearchDataPurgeInspection,
        *,
        connection: Connection | None = None,
    ) -> dict[str, int]:
        """Physically remove obsolete Research containers in one fenced transaction.

        Artifact reclamation is derived from the exact obsolete closure and is
        allowed only when no surviving Product, Round or incoming lineage keeps
        the artifact alive. Product preimages are fenced for the transaction.
        """

        if inspection.blockers:
            raise RuntimeError("research_purge_inspection_blocked")
        fresh = self.inspect(connection=connection)
        if fresh.fingerprint != inspection.fingerprint:
            raise RuntimeError("research_purge_inspection_changed")
        deleted: dict[str, int] = {}
        owns_transaction = connection is None
        with self._transaction(connection) as connection:
            if connection.get_transaction() is None:
                raise RuntimeError("research_purge_transaction_missing")
            if owns_transaction:
                connection.execute(text("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE"))
            connection.execute(text("SELECT pg_advisory_xact_lock(220005133)"))
            canonical = connection.scalar(
                text(
                    "SELECT research_round_id FROM workspace.v022_research_round "
                    "WHERE research_round_id=:round FOR UPDATE"
                ),
                {"round": inspection.canonical_round_id},
            )
            if canonical != inspection.canonical_round_id:
                raise RuntimeError("research_purge_canonical_round_changed")
            connection.execute(
                text(
                    "LOCK TABLE product.v022_product_enrollment,"
                    "product.v022_execution_version IN SHARE MODE"
                )
            )
            product_count = int(
                connection.scalar(
                    text("SELECT count(*) FROM product.v022_product_enrollment")
                )
                or 0
            )
            if product_count != len(inspection.product_preimage):
                raise RuntimeError("research_purge_product_set_changed")
            locked_product_preimage = tuple(
                dict(row)
                for row in connection.execute(
                    text(
                        """
                        SELECT enrollment.product_enrollment_id,
                               enrollment.enrollment_fingerprint,
                               execution.execution_version_id,
                               execution.execution_fingerprint,
                               execution.configuration_snapshot_id,
                               execution.promotion_result_evidence_snapshot_id,
                               head.recommendation_head_activation_id,
                               head.activation_fingerprint,
                               recommendation.product_recommendation_id,
                               recommendation.recommendation_fingerprint
                          FROM product.v022_product_enrollment enrollment
                          JOIN product.v022_execution_version execution
                            ON execution.execution_version_id=enrollment.execution_version_id
                          LEFT JOIN LATERAL (
                            SELECT activation.recommendation_head_activation_id,
                                   activation.product_recommendation_id,
                                   activation.activation_fingerprint
                              FROM product.v023_recommendation_head_activation activation
                             WHERE activation.product_enrollment_id=
                                   enrollment.product_enrollment_id
                             ORDER BY activation.sequence_number DESC,
                                      activation.created_at DESC
                             LIMIT 1
                          ) head ON true
                          LEFT JOIN product.v023_product_recommendation recommendation
                            ON recommendation.product_recommendation_id=
                               head.product_recommendation_id
                         ORDER BY enrollment.product_enrollment_id
                        """
                    )
                ).mappings()
            )
            if locked_product_preimage != inspection.product_preimage:
                raise RuntimeError("research_purge_product_preimage_changed")
            connection.execute(
                text(
                    "CREATE TEMP TABLE research_purge_row_allowlist ("
                    "schema_name text NOT NULL,table_name text NOT NULL,"
                    "row_fingerprint text NOT NULL,row_document jsonb NOT NULL) "
                    "ON COMMIT DROP"
                )
            )
            connection.execute(
                text(
                    "CREATE INDEX ON research_purge_row_allowlist "
                    "(schema_name,table_name,row_fingerprint)"
                )
            )
            connection.execute(
                text(
                    "SELECT set_config('style_rotation.research_purge',"
                    "'v0.23-research-purge',true)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_round ON COMMIT DROP AS "
                    "SELECT research_round_id FROM workspace.v022_research_round "
                    "WHERE research_round_id<>:canonical"
                ),
                {"canonical": inspection.canonical_round_id},
            )
            actual_rounds = int(connection.scalar(text("SELECT count(*) FROM purge_round")))
            if actual_rounds != len(inspection.candidate_round_ids):
                raise RuntimeError("research_purge_round_set_changed")
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_batch ON COMMIT DROP AS "
                    "SELECT DISTINCT binding.suite_launch_batch_id "
                    "FROM experiment.v022_suite_launch_batch_round binding "
                    "JOIN purge_round USING (research_round_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_suite ON COMMIT DROP AS "
                    "SELECT DISTINCT child.research_suite_id "
                    "FROM experiment.v022_suite_launch_batch_child child "
                    "JOIN purge_batch USING (suite_launch_batch_id) "
                    "WHERE NOT EXISTS (SELECT 1 FROM experiment.v022_suite_launch_batch_child keep_child "
                    "JOIN experiment.v022_suite_launch_batch_round keep_round "
                    "USING (suite_launch_batch_id) WHERE keep_child.research_suite_id="
                    "child.research_suite_id AND keep_round.research_round_id=:canonical) "
                    "UNION SELECT suite.research_suite_id "
                    "FROM experiment.v022_research_suite suite "
                    "WHERE NOT EXISTS (SELECT 1 "
                    "FROM experiment.v022_suite_launch_batch_child child "
                    "WHERE child.research_suite_id=suite.research_suite_id)"
                ),
                {"canonical": inspection.canonical_round_id},
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_runtime_plan ON COMMIT DROP AS "
                    "SELECT plan.suite_runtime_plan_id FROM experiment.v022_suite_runtime_plan plan "
                    "JOIN purge_suite USING (research_suite_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_ranking_release ON COMMIT DROP AS "
                    "SELECT rr.ranking_cohort_release_id "
                    "FROM experiment.v022_ranking_cohort_release_round rr "
                    "JOIN purge_round USING (research_round_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_branch ON COMMIT DROP AS "
                    "SELECT branch.research_suite_branch_id "
                    "FROM experiment.v022_research_suite_branch branch "
                    "JOIN purge_suite USING (research_suite_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_graph_run ON COMMIT DROP AS "
                    + self.PURGE_GRAPH_RUN_SELECTION_SQL
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_work_candidate ON COMMIT DROP AS "
                    "SELECT DISTINCT consumer.graph_work_item_id "
                    "FROM workspace.v022_graph_work_consumer consumer "
                    "JOIN purge_graph_run run USING (graph_run_id) "
                    "WHERE NOT EXISTS (SELECT 1 FROM workspace.v022_graph_work_consumer keep "
                    "WHERE keep.graph_work_item_id=consumer.graph_work_item_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_graph_run candidate "
                    "WHERE candidate.graph_run_id=keep.graph_run_id)) "
                    "UNION SELECT work.graph_work_item_id "
                    "FROM workspace.v022_graph_work_item work "
                    "WHERE work.status IN ("
                    "'completed','failed','cancelled','invalidated',"
                    "'reused','blocked_upstream_failed') "
                    "AND NOT EXISTS (SELECT 1 FROM workspace.v022_graph_work_consumer consumer "
                    "WHERE consumer.graph_work_item_id=work.graph_work_item_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_work ON COMMIT DROP AS "
                    "SELECT candidate.graph_work_item_id FROM purge_work_candidate candidate "
                    "WHERE NOT EXISTS (SELECT 1 FROM workspace.v022_graph_work_dependency dependency "
                    "WHERE (dependency.upstream_work_item_id=candidate.graph_work_item_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_work_candidate other "
                    "WHERE other.graph_work_item_id=dependency.downstream_work_item_id)) "
                    "OR (dependency.downstream_work_item_id=candidate.graph_work_item_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_work_candidate other "
                    "WHERE other.graph_work_item_id=dependency.upstream_work_item_id)))"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_aggregation ON COMMIT DROP AS "
                    "SELECT DISTINCT binding.aggregation_run_id "
                    "FROM aggregation.graph_run_aggregation_binding binding "
                    "JOIN purge_work work USING (graph_work_item_id) "
                    "WHERE NOT EXISTS (SELECT 1 FROM aggregation.graph_run_aggregation_binding keep "
                    "WHERE keep.aggregation_run_id=binding.aggregation_run_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_work candidate "
                    "WHERE candidate.graph_work_item_id=keep.graph_work_item_id)) "
                    "AND NOT EXISTS (SELECT 1 FROM product.v022_product_ensemble_state product_state "
                    "WHERE product_state.source_aggregation_run_id=binding.aggregation_run_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_node ON COMMIT DROP AS "
                    "SELECT DISTINCT binding.node_run_id "
                    "FROM processing.graph_run_node_binding binding "
                    "JOIN purge_work work USING (graph_work_item_id) "
                    "WHERE NOT EXISTS (SELECT 1 FROM processing.graph_run_node_binding keep "
                    "WHERE keep.node_run_id=binding.node_run_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_work candidate "
                    "WHERE candidate.graph_work_item_id=keep.graph_work_item_id))"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_node_bundle ON COMMIT DROP AS "
                    "SELECT bundle.node_output_bundle_id FROM processing.node_output_bundle bundle "
                    "JOIN purge_node node USING (node_run_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_suite_materialization ON COMMIT DROP AS "
                    "SELECT binding.* "
                    "FROM experiment.v023_suite_materialization_binding binding "
                    "JOIN purge_suite USING (research_suite_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_signal_materialization_binding ON COMMIT DROP AS "
                    "SELECT binding.graph_signal_materialization_binding_id "
                    "FROM workspace.v023_graph_signal_materialization_binding binding "
                    "WHERE NOT EXISTS (SELECT 1 FROM experiment.v023_suite_materialization_binding pin "
                    "WHERE pin.graph_signal_materialization_binding_id="
                    "binding.graph_signal_materialization_binding_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_suite s "
                    "WHERE s.research_suite_id=pin.research_suite_id)) "
                    "AND NOT EXISTS (SELECT 1 FROM experiment.v022_suite_runtime_plan plan "
                    "WHERE plan.v023_signal_materialization_artifact_id="
                    "binding.signal_materialization_artifact_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_runtime_plan p "
                    "WHERE p.suite_runtime_plan_id=plan.suite_runtime_plan_id)) "
                    "AND NOT EXISTS (SELECT 1 FROM lineage.artifact_dependency dependency "
                    "WHERE dependency.depends_on_artifact_id="
                    "binding.signal_materialization_artifact_id "
                    "AND NOT EXISTS (SELECT 1 FROM aggregation.aggregation_run run "
                    "JOIN purge_aggregation candidate USING (aggregation_run_id) "
                    "WHERE run.artifact_id=dependency.artifact_id) "
                    "AND NOT EXISTS (SELECT 1 FROM processing.node_run run "
                    "JOIN purge_node candidate USING (node_run_id) "
                    "WHERE run.artifact_id=dependency.artifact_id)) "
                    "AND NOT EXISTS (SELECT 1 FROM product.v022_product_strong_artifact product "
                    "WHERE product.artifact_id=binding.signal_materialization_artifact_id) "
                    "AND NOT EXISTS (SELECT 1 FROM product.v022_product_runtime_stage_input stage "
                    "WHERE stage.input_artifact_id=binding.signal_materialization_artifact_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_factor_materialization_binding ON COMMIT DROP AS "
                    "SELECT binding.graph_factor_materialization_binding_id "
                    "FROM workspace.v023_graph_factor_materialization_binding binding "
                    "WHERE NOT EXISTS (SELECT 1 FROM experiment.v023_suite_materialization_binding pin "
                    "WHERE pin.graph_factor_materialization_binding_id="
                    "binding.graph_factor_materialization_binding_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_suite s "
                    "WHERE s.research_suite_id=pin.research_suite_id)) "
                    "AND NOT EXISTS (SELECT 1 FROM experiment.v022_suite_runtime_plan plan "
                    "WHERE plan.v023_factor_materialization_artifact_id="
                    "binding.factor_materialization_artifact_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_runtime_plan p "
                    "WHERE p.suite_runtime_plan_id=plan.suite_runtime_plan_id)) "
                    "AND NOT EXISTS (SELECT 1 FROM workspace.v023_graph_signal_materialization_binding signal "
                    "WHERE signal.factor_materialization_artifact_id="
                    "binding.factor_materialization_artifact_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_signal_materialization_binding candidate "
                    "WHERE candidate.graph_signal_materialization_binding_id="
                    "signal.graph_signal_materialization_binding_id)) "
                    "AND NOT EXISTS (SELECT 1 FROM lineage.artifact_dependency dependency "
                    "WHERE dependency.depends_on_artifact_id="
                    "binding.factor_materialization_artifact_id "
                    "AND NOT EXISTS (SELECT 1 FROM workspace.v023_graph_signal_materialization_binding signal "
                    "JOIN purge_signal_materialization_binding candidate USING "
                    "(graph_signal_materialization_binding_id) "
                    "WHERE signal.signal_materialization_artifact_id=dependency.artifact_id) "
                    "AND NOT EXISTS (SELECT 1 FROM aggregation.aggregation_run run "
                    "JOIN purge_aggregation candidate USING (aggregation_run_id) "
                    "WHERE run.artifact_id=dependency.artifact_id) "
                    "AND NOT EXISTS (SELECT 1 FROM processing.node_run run "
                    "JOIN purge_node candidate USING (node_run_id) "
                    "WHERE run.artifact_id=dependency.artifact_id)) "
                    "AND NOT EXISTS (SELECT 1 FROM product.v022_product_strong_artifact product "
                    "WHERE product.artifact_id=binding.factor_materialization_artifact_id) "
                    "AND NOT EXISTS (SELECT 1 FROM product.v022_product_runtime_stage_input stage "
                    "WHERE stage.input_artifact_id=binding.factor_materialization_artifact_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_artifact_candidate ON COMMIT DROP AS "
                    "SELECT DISTINCT root.artifact_id "
                    "FROM ops.v022_research_round_artifact root "
                    "JOIN purge_round round USING (research_round_id) "
                    "UNION SELECT binding.signal_materialization_artifact_id "
                    "FROM workspace.v023_graph_signal_materialization_binding binding "
                    "JOIN purge_signal_materialization_binding candidate USING "
                    "(graph_signal_materialization_binding_id) "
                    "UNION SELECT binding.factor_materialization_artifact_id "
                    "FROM workspace.v023_graph_factor_materialization_binding binding "
                    "JOIN purge_factor_materialization_binding candidate USING "
                    "(graph_factor_materialization_binding_id) "
                    "UNION SELECT run.artifact_id FROM aggregation.aggregation_run run "
                    "JOIN purge_aggregation USING (aggregation_run_id) "
                    "UNION SELECT run.artifact_id FROM processing.node_run run "
                    "JOIN purge_node USING (node_run_id)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_artifact ON COMMIT DROP AS "
                    "SELECT candidate.artifact_id FROM purge_artifact_candidate candidate "
                    "WHERE NOT EXISTS (SELECT 1 FROM product.v022_product_strong_artifact product_root "
                    "WHERE product_root.artifact_id=candidate.artifact_id) "
                    "AND NOT EXISTS (SELECT 1 FROM ops.v022_research_round_artifact keep_root "
                    "WHERE keep_root.artifact_id=candidate.artifact_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_round old_round "
                    "WHERE old_round.research_round_id=keep_root.research_round_id)) "
                    "AND NOT EXISTS (SELECT 1 FROM lineage.artifact_dependency incoming "
                    "WHERE incoming.depends_on_artifact_id=candidate.artifact_id "
                    "AND NOT EXISTS (SELECT 1 FROM purge_artifact_candidate owner "
                    "WHERE owner.artifact_id=incoming.artifact_id))"
                )
            )

            runtime_steps = (
                ("experiment.v022_portfolio_cell_runtime_result", "EXISTS (SELECT 1 FROM purge_work w WHERE w.graph_work_item_id=target.graph_work_item_id)"),
                ("strategy.v022_merged_portfolio_target_path", "EXISTS (SELECT 1 FROM purge_work w WHERE w.graph_work_item_id=target.graph_work_item_id)"),
                ("defense.v022_defense_decision_path", "EXISTS (SELECT 1 FROM purge_work w WHERE w.graph_work_item_id=target.graph_work_item_id)"),
                ("strategy.v022_strategy_target_path", "EXISTS (SELECT 1 FROM purge_work w WHERE w.graph_work_item_id=target.graph_work_item_id)"),
                ("aggregation.v023_trainable_fold_checkpoint", "EXISTS (SELECT 1 FROM purge_work w WHERE w.graph_work_item_id=target.graph_work_item_id)"),
                ("aggregation.v022_trainable_aggregation_diagnostic", "EXISTS (SELECT 1 FROM purge_aggregation a WHERE a.aggregation_run_id=target.aggregation_run_id)"),
                ("aggregation.aggregation_run_cache_entry", "EXISTS (SELECT 1 FROM purge_aggregation a WHERE a.aggregation_run_id=target.aggregation_run_id)"),
                ("aggregation.aggregation_run_output", "EXISTS (SELECT 1 FROM purge_aggregation a WHERE a.aggregation_run_id=target.aggregation_run_id)"),
                ("aggregation.aggregation_run_input", "EXISTS (SELECT 1 FROM purge_aggregation a WHERE a.aggregation_run_id=target.aggregation_run_id)"),
                ("aggregation.graph_run_aggregation_binding", "EXISTS (SELECT 1 FROM purge_aggregation a WHERE a.aggregation_run_id=target.aggregation_run_id)"),
                ("aggregation.aggregation_run", "EXISTS (SELECT 1 FROM purge_aggregation a WHERE a.aggregation_run_id=target.aggregation_run_id)"),
                ("processing.graph_run_node_binding", "EXISTS (SELECT 1 FROM purge_node n WHERE n.node_run_id=target.node_run_id)"),
                ("processing.v023_node_execution_attempt", "EXISTS (SELECT 1 FROM purge_node n WHERE n.node_run_id=target.node_run_id)"),
                ("processing.node_run_cache_entry", "EXISTS (SELECT 1 FROM purge_node n WHERE n.node_run_id=target.node_run_id)"),
                ("processing.node_checkpoint", "EXISTS (SELECT 1 FROM purge_node n WHERE n.node_run_id=target.node_run_id)"),
                ("processing.node_output_bundle_member", "EXISTS (SELECT 1 FROM purge_node_bundle b WHERE b.node_output_bundle_id=target.node_output_bundle_id)"),
                ("processing.node_output_bundle", "EXISTS (SELECT 1 FROM purge_node_bundle b WHERE b.node_output_bundle_id=target.node_output_bundle_id)"),
                ("processing.node_run_output", "EXISTS (SELECT 1 FROM purge_node n WHERE n.node_run_id=target.node_run_id)"),
                ("processing.node_run_input", "EXISTS (SELECT 1 FROM purge_node n WHERE n.node_run_id=target.node_run_id)"),
                ("processing.node_run_partition", "EXISTS (SELECT 1 FROM purge_node n WHERE n.node_run_id=target.node_run_id)"),
                ("processing.node_run", "EXISTS (SELECT 1 FROM purge_node n WHERE n.node_run_id=target.node_run_id)"),
                ("aggregation.graph_run_aggregation_binding", "EXISTS (SELECT 1 FROM purge_graph_run r WHERE r.graph_run_id=target.graph_run_id)"),
                ("processing.graph_run_node_binding", "EXISTS (SELECT 1 FROM purge_graph_run r WHERE r.graph_run_id=target.graph_run_id)"),
                ("strategy.v022_strategy_target_runtime", "EXISTS (SELECT 1 FROM purge_graph_run r WHERE r.graph_run_id=target.graph_run_id)"),
                ("strategy.v022_sleeve_merge_runtime", "EXISTS (SELECT 1 FROM purge_graph_run r WHERE r.graph_run_id=target.graph_run_id)"),
                ("defense.v022_defense_run", "EXISTS (SELECT 1 FROM purge_graph_run r WHERE r.graph_run_id=target.graph_run_id)"),
            )
            for table, predicate in runtime_steps:
                deleted[table] = deleted.get(table, 0) + self._allow_and_delete(
                    connection, table, predicate
                )

            steps = (
                ("experiment.v023_suite_ranking_finalization", "EXISTS (SELECT 1 FROM purge_suite s WHERE s.research_suite_id=target.research_suite_id)"),
                ("experiment.v022_portfolio_cell_work_spec", "EXISTS (SELECT 1 FROM purge_runtime_plan p WHERE p.suite_runtime_plan_id=target.suite_runtime_plan_id)"),
                ("strategy.v022_sleeve_merge_work_spec", "EXISTS (SELECT 1 FROM purge_runtime_plan p WHERE p.suite_runtime_plan_id=target.suite_runtime_plan_id)"),
                ("defense.v022_defense_decision_work_spec", "EXISTS (SELECT 1 FROM purge_runtime_plan p WHERE p.suite_runtime_plan_id=target.suite_runtime_plan_id)"),
                ("strategy.v022_strategy_target_work_spec", "EXISTS (SELECT 1 FROM purge_runtime_plan p WHERE p.suite_runtime_plan_id=target.suite_runtime_plan_id)"),
                ("workspace.v022_graph_work_dependency", "EXISTS (SELECT 1 FROM purge_work w WHERE w.graph_work_item_id=target.upstream_work_item_id) AND EXISTS (SELECT 1 FROM purge_work w WHERE w.graph_work_item_id=target.downstream_work_item_id)"),
                ("workspace.v022_graph_work_consumer", "EXISTS (SELECT 1 FROM purge_graph_run r WHERE r.graph_run_id=target.graph_run_id)"),
                ("experiment.v023_suite_runtime_planning_failure", "EXISTS (SELECT 1 FROM purge_suite s WHERE s.research_suite_id=target.research_suite_id)"),
                ("experiment.v022_suite_runtime_plan", "EXISTS (SELECT 1 FROM purge_runtime_plan p WHERE p.suite_runtime_plan_id=target.suite_runtime_plan_id)"),
                ("experiment.v023_suite_materialization_binding", "EXISTS (SELECT 1 FROM purge_suite s WHERE s.research_suite_id=target.research_suite_id)"),
                ("experiment.v022_research_cell_evaluation_data_context_binding", "EXISTS (SELECT 1 FROM experiment.v022_research_cell cell JOIN purge_suite s USING (research_suite_id) WHERE cell.research_cell_id=target.research_cell_id)"),
                ("experiment.v022_research_cell", "EXISTS (SELECT 1 FROM purge_suite s WHERE s.research_suite_id=target.research_suite_id)"),
                ("experiment.v022_research_suite_branch", "EXISTS (SELECT 1 FROM purge_branch b WHERE b.research_suite_branch_id=target.research_suite_branch_id)"),
                ("experiment.v022_research_suite_evaluation_cohort_binding", "EXISTS (SELECT 1 FROM purge_suite s WHERE s.research_suite_id=target.research_suite_id)"),
                ("experiment.v022_research_suite_graph_run_binding", "EXISTS (SELECT 1 FROM purge_suite s WHERE s.research_suite_id=target.research_suite_id)"),
                ("experiment.v022_suite_launch_batch_child", "EXISTS (SELECT 1 FROM purge_batch b WHERE b.suite_launch_batch_id=target.suite_launch_batch_id)"),
                ("experiment.v022_suite_launch_batch_event", "EXISTS (SELECT 1 FROM purge_batch b WHERE b.suite_launch_batch_id=target.suite_launch_batch_id)"),
                ("experiment.v022_suite_launch_batch_round", "EXISTS (SELECT 1 FROM purge_batch b WHERE b.suite_launch_batch_id=target.suite_launch_batch_id)"),
                ("experiment.v022_suite_launch_batch", "EXISTS (SELECT 1 FROM purge_batch b WHERE b.suite_launch_batch_id=target.suite_launch_batch_id)"),
                ("experiment.v022_research_suite", "EXISTS (SELECT 1 FROM purge_suite s WHERE s.research_suite_id=target.research_suite_id)"),
                ("workspace.v022_graph_work_item", "EXISTS (SELECT 1 FROM purge_work w WHERE w.graph_work_item_id=target.graph_work_item_id)"),
                ("workspace.v022_graph_run", "EXISTS (SELECT 1 FROM purge_graph_run r WHERE r.graph_run_id=target.graph_run_id)"),
                ("experiment.v022_ranking_cohort_member", "EXISTS (SELECT 1 FROM purge_ranking_release rr WHERE rr.ranking_cohort_release_id=target.ranking_cohort_release_id)"),
                ("experiment.v022_ranking_cohort_release_round", "EXISTS (SELECT 1 FROM purge_round r WHERE r.research_round_id=target.research_round_id)"),
                ("experiment.v022_ranking_cohort_release", "EXISTS (SELECT 1 FROM purge_ranking_release rr WHERE rr.ranking_cohort_release_id=target.ranking_cohort_release_id)"),
                ("workspace.v023_graph_signal_materialization_binding", "EXISTS (SELECT 1 FROM purge_signal_materialization_binding candidate WHERE candidate.graph_signal_materialization_binding_id=target.graph_signal_materialization_binding_id)"),
                ("workspace.v023_graph_factor_materialization_binding", "EXISTS (SELECT 1 FROM purge_factor_materialization_binding candidate WHERE candidate.graph_factor_materialization_binding_id=target.graph_factor_materialization_binding_id)"),
                ("ops.v022_research_round_gc_object", "EXISTS (SELECT 1 FROM ops.v022_research_round_gc_plan plan JOIN purge_round r USING (research_round_id) WHERE plan.research_round_gc_plan_id=target.research_round_gc_plan_id)"),
                ("ops.v022_research_round_gc_tombstone", "EXISTS (SELECT 1 FROM purge_round r WHERE r.research_round_id=target.research_round_id)"),
                ("ops.v022_research_round_gc_plan", "EXISTS (SELECT 1 FROM purge_round r WHERE r.research_round_id=target.research_round_id)"),
                ("workspace.v022_graph_draft_revision_round", "EXISTS (SELECT 1 FROM purge_round r WHERE r.research_round_id=target.research_round_id)"),
                ("workspace.v022_research_round", "EXISTS (SELECT 1 FROM purge_round r WHERE r.research_round_id=target.research_round_id)"),
            )
            for table, predicate in steps:
                deleted[table] = self._allow_and_delete(connection, table, predicate)

            for table, predicate in (
                ("lineage.artifact_dependency", "EXISTS (SELECT 1 FROM purge_artifact a WHERE a.artifact_id=target.artifact_id)"),
                ("lineage.artifact_invalidation", "EXISTS (SELECT 1 FROM purge_artifact a WHERE a.artifact_id=target.artifact_id)"),
                ("lineage.artifact_status_event", "EXISTS (SELECT 1 FROM purge_artifact a WHERE a.artifact_id=target.artifact_id)"),
                ("lineage.lineage_manifest", "EXISTS (SELECT 1 FROM purge_artifact a WHERE a.artifact_id=target.root_artifact_id)"),
                ("lineage.artifact", "EXISTS (SELECT 1 FROM purge_artifact a WHERE a.artifact_id=target.artifact_id)"),
            ):
                deleted[table] = self._allow_and_delete(connection, table, predicate)

            connection.execute(
                text(
                    "CREATE TEMP TABLE keep_revision ON COMMIT DROP AS "
                    "WITH RECURSIVE seed(graph_draft_id,revision) AS ("
                    " SELECT draft.graph_draft_id,draft.current_revision "
                    " FROM workspace.v022_graph_draft draft "
                    " WHERE draft.graph_draft_id=:canonical_draft "
                    " UNION SELECT batch.source_graph_draft_id,"
                    "batch.source_graph_draft_revision "
                    " FROM experiment.v022_suite_launch_batch batch "
                    " UNION SELECT job.graph_draft_id,job.graph_draft_revision "
                    " FROM workspace.v022_asset_data_export_job job"
                    " UNION SELECT binding.graph_draft_id,binding.revision "
                    " FROM workspace.v022_graph_draft_revision_round binding"
                    "), protected(graph_draft_id,revision) AS ("
                    " SELECT graph_draft_id,revision FROM seed UNION "
                    " SELECT draft.cloned_from_graph_draft_id,draft.cloned_from_revision "
                    " FROM workspace.v022_graph_draft draft JOIN protected p "
                    " ON p.graph_draft_id=draft.graph_draft_id "
                    " WHERE draft.cloned_from_graph_draft_id IS NOT NULL"
                    ") SELECT DISTINCT graph_draft_id,revision FROM protected"
                ),
                {"canonical_draft": inspection.canonical_draft_id},
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE keep_draft ON COMMIT DROP AS "
                    "SELECT DISTINCT graph_draft_id FROM keep_revision"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE purge_draft ON COMMIT DROP AS "
                    "SELECT draft.graph_draft_id FROM workspace.v022_graph_draft draft "
                    "WHERE NOT EXISTS (SELECT 1 FROM keep_draft keep "
                    "WHERE keep.graph_draft_id=draft.graph_draft_id)"
                )
            )
            while True:
                leaf_count = int(
                    connection.scalar(
                        text(
                            "SELECT count(*) FROM purge_draft leaf WHERE NOT EXISTS ("
                            "SELECT 1 FROM workspace.v022_graph_draft child "
                            "JOIN purge_draft child_purge ON child_purge.graph_draft_id="
                            "child.graph_draft_id WHERE child.cloned_from_graph_draft_id="
                            "leaf.graph_draft_id)"
                        )
                    )
                    or 0
                )
                if leaf_count == 0:
                    remaining = int(
                        connection.scalar(text("SELECT count(*) FROM purge_draft")) or 0
                    )
                    if remaining:
                        raise RuntimeError("research_purge_draft_clone_cycle")
                    break
                connection.execute(
                    text(
                        "CREATE TEMP TABLE purge_draft_leaf ON COMMIT DROP AS "
                        "SELECT leaf.graph_draft_id FROM purge_draft leaf WHERE NOT EXISTS ("
                        "SELECT 1 FROM workspace.v022_graph_draft child "
                        "JOIN purge_draft child_purge ON child_purge.graph_draft_id="
                        "child.graph_draft_id WHERE child.cloned_from_graph_draft_id="
                        "leaf.graph_draft_id)"
                    )
                )
                for table, predicate in (
                    ("workspace.v022_graph_change_preview", "EXISTS (SELECT 1 FROM purge_draft_leaf leaf WHERE leaf.graph_draft_id=target.graph_draft_id)"),
                    ("workspace.v022_graph_draft_compile_binding", "EXISTS (SELECT 1 FROM purge_draft_leaf leaf WHERE leaf.graph_draft_id=target.graph_draft_id)"),
                    ("workspace.v022_graph_draft_event", "EXISTS (SELECT 1 FROM purge_draft_leaf leaf WHERE leaf.graph_draft_id=target.graph_draft_id)"),
                    ("workspace.v022_graph_draft_revision", "EXISTS (SELECT 1 FROM purge_draft_leaf leaf WHERE leaf.graph_draft_id=target.graph_draft_id)"),
                    ("workspace.v022_graph_draft", "EXISTS (SELECT 1 FROM purge_draft_leaf leaf WHERE leaf.graph_draft_id=target.graph_draft_id)"),
                ):
                    deleted[table] = deleted.get(table, 0) + self._allow_and_delete(
                        connection, table, predicate
                    )
                connection.execute(
                    text(
                        "DELETE FROM purge_draft target WHERE EXISTS "
                        "(SELECT 1 FROM purge_draft_leaf leaf "
                        "WHERE leaf.graph_draft_id=target.graph_draft_id)"
                    )
                )
                connection.execute(text("DROP TABLE purge_draft_leaf"))

            deleted["workspace.v022_graph_change_preview"] = deleted.get(
                "workspace.v022_graph_change_preview", 0
            ) + self._allow_and_delete(
                connection,
                "workspace.v022_graph_change_preview",
                "NOT EXISTS (SELECT 1 FROM keep_revision keep WHERE "
                "keep.graph_draft_id=target.graph_draft_id AND "
                "keep.revision=target.base_revision)",
            )
            deleted["workspace.v022_graph_draft_event"] = deleted.get(
                "workspace.v022_graph_draft_event", 0
            ) + self._allow_and_delete(
                connection,
                "workspace.v022_graph_draft_event",
                "NOT (EXISTS (SELECT 1 FROM keep_revision keep WHERE "
                "keep.graph_draft_id=target.graph_draft_id AND "
                "keep.revision=target.base_revision) AND EXISTS "
                "(SELECT 1 FROM keep_revision keep WHERE keep.graph_draft_id="
                "target.graph_draft_id AND keep.revision=target.resulting_revision))",
            )
            deleted["workspace.v022_graph_draft_compile_binding"] = deleted.get(
                "workspace.v022_graph_draft_compile_binding", 0
            ) + self._allow_and_delete(
                connection,
                "workspace.v022_graph_draft_compile_binding",
                "NOT EXISTS (SELECT 1 FROM keep_revision keep WHERE "
                "keep.graph_draft_id=target.graph_draft_id AND "
                "keep.revision=target.graph_draft_revision)",
            )
            deleted["workspace.v022_graph_draft_revision"] = deleted.get(
                "workspace.v022_graph_draft_revision", 0
            ) + self._allow_and_delete(
                connection,
                "workspace.v022_graph_draft_revision",
                "NOT EXISTS (SELECT 1 FROM keep_revision keep WHERE "
                "keep.graph_draft_id=target.graph_draft_id AND "
                "keep.revision=target.revision)",
            )
        return deleted

    def verify(self, inspection: ResearchDataPurgeInspection) -> dict[str, Any]:
        current = self.inspect()
        if current.product_preimage != inspection.product_preimage:
            raise RuntimeError("research_purge_product_preimage_changed")
        if current.canonical_round_id != inspection.canonical_round_id:
            raise RuntimeError("research_purge_canonical_round_changed")
        if current.candidate_round_ids:
            raise RuntimeError("research_purge_obsolete_rounds_remain")
        old_gc = sum(
            count
            for table, count in current.table_counts.items()
            if table.startswith("ops.v022_research_round_gc_")
        )
        if old_gc:
            raise RuntimeError("research_purge_old_gc_rows_remain")
        runtime = RuntimeReconciler(self._engine).inspect()
        if not runtime.healthy:
            raise RuntimeError(
                "research_purge_runtime_invariants_failed:" + str(runtime.to_dict())
            )
        return {
            "canonical_round_id": str(current.canonical_round_id),
            "product_count": len(current.product_preimage),
            "table_counts": current.table_counts,
            "runtime": runtime.to_dict(),
        }

    @staticmethod
    def normalized_document(inspection: ResearchDataPurgeInspection) -> str:
        return json.dumps(asdict(inspection), default=str, sort_keys=True, separators=(",", ":"))
