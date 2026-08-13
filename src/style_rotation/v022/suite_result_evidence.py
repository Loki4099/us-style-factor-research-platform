from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any, cast

from sqlalchemy import Engine, text

from style_rotation.lineage.service import DependencyInput
from style_rotation.v022.experiment_identity import (
    CommonEvaluationPanelService,
    PanelObservation,
    ResultEvidencePublication,
    ResultEvidenceService,
)


@dataclass(frozen=True, slots=True)
class SuiteResultEvidencePublication:
    research_suite_id: uuid.UUID
    publications: tuple[ResultEvidencePublication, ...]


class SuiteResultEvidenceService:
    """Promote completed typed Cell results into immutable v0.22 research evidence."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._panels = CommonEvaluationPanelService(engine)
        self._evidence = ResultEvidenceService(engine)

    def publish(self, research_suite_id: uuid.UUID) -> SuiteResultEvidencePublication:
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    text(
                        """
                        SELECT run.status AS run_status,
                               result.artifact_id AS result_artifact_id,
                               result.payload_manifest_artifact_id,
                               result.configuration_snapshot_id,
                               result.effective_start,result.effective_end,
                               result.result_fingerprint,
                               result.logical_payload_fingerprint,
                               result.manifest_hash,result.outcome,
                               result.quality_status,result.result_document,
                               data_context.artifact_id AS data_context_artifact_id,
                               data_context.context_fingerprint,
                               data_context.asset_context_document,
                               evaluation.artifact_id AS evaluation_artifact_id,
                               evaluation.context_fingerprint AS evaluation_fingerprint
                          FROM experiment.v022_research_suite_graph_run_binding suite_run
                          JOIN workspace.v022_graph_run run
                            ON run.graph_run_id=suite_run.graph_run_id
                          JOIN experiment.v022_suite_runtime_plan plan
                            ON plan.graph_run_id=run.graph_run_id
                          JOIN experiment.v022_portfolio_cell_work_spec spec
                            ON spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                          JOIN experiment.v022_portfolio_cell_runtime_result result
                            ON result.graph_work_item_id=spec.graph_work_item_id
                          JOIN experiment.v022_configuration_execution_context_binding binding
                            ON binding.configuration_snapshot_id=
                               result.configuration_snapshot_id
                          JOIN workspace.v022_compiled_execution_data_context data_context
                            ON data_context.compiled_execution_data_context_id=
                               binding.compiled_execution_data_context_id
                          JOIN experiment.v022_portfolio_evaluation_data_context evaluation
                            ON evaluation.portfolio_evaluation_data_context_id=
                               spec.portfolio_evaluation_data_context_id
                         WHERE suite_run.research_suite_id=:suite
                         ORDER BY result.configuration_snapshot_id
                        """
                    ),
                    {"suite": research_suite_id},
                )
                .mappings()
                .all()
            )
        if not rows:
            raise ValueError("Completed v0.22 Suite has no typed Portfolio Cell results")
        if any(row["run_status"] != "completed" for row in rows):
            raise ValueError("Result Evidence requires a completed v0.22 Graph Run")

        publications: list[ResultEvidencePublication] = []
        for row in rows:
            document = cast(dict[str, Any], row["result_document"])
            quality = cast(dict[str, Any], document["quality"])
            sessions = tuple(
                sorted(
                    {
                        date.fromisoformat(cast(str, item["session_date"]))
                        for item in cast(list[dict[str, Any]], document["net_path"])
                    }
                )
            )
            members = cast(
                list[dict[str, Any]],
                cast(dict[str, Any], row["asset_context_document"])["members"],
            )
            asset_keys = tuple(sorted(cast(str, item["security_key"]) for item in members))
            if not sessions or not asset_keys:
                raise ValueError("Accepted Portfolio result has no exact evaluation panel")
            observations = tuple(
                PanelObservation(session, asset_key)
                for session in sessions
                for asset_key in asset_keys
            )
            panel = self._panels.publish(
                evidence_class="locked_historical_test",
                observations=observations,
                panel_document={
                    "mask_policy": "exact_portfolio_path_asset_cross_product_v1",
                    "effective_start": row["effective_start"].isoformat(),
                    "effective_end": row["effective_end"].isoformat(),
                    "compiled_execution_data_context_fingerprint": row[
                        "context_fingerprint"
                    ],
                    "portfolio_evaluation_data_context_fingerprint": row[
                        "evaluation_fingerprint"
                    ],
                },
                dependencies=(
                    DependencyInput(row["evaluation_artifact_id"], "evaluation_context", 0),
                ),
            )
            publications.append(
                self._evidence.publish(
                    result_artifact_id=row["result_artifact_id"],
                    configuration_snapshot_id=row["configuration_snapshot_id"],
                    common_evaluation_panel_id=panel.common_evaluation_panel_id,
                    evidence_class="locked_historical_test",
                    evidence_document={
                        "interval": [
                            row["effective_start"].isoformat(),
                            row["effective_end"].isoformat(),
                        ],
                        "result_fingerprint": row["result_fingerprint"],
                        "logical_payload_fingerprint": row[
                            "logical_payload_fingerprint"
                        ],
                        "manifest_hash": row["manifest_hash"],
                        "portfolio_evaluation_data_context_fingerprint": row[
                            "evaluation_fingerprint"
                        ],
                    },
                    quality_document={
                        "state": row["quality_status"],
                        "outcome": row["outcome"],
                        "reason_code": quality["reason_code"],
                        "details": quality["details"],
                        "metric_document": quality["metric_document"],
                    },
                    runtime_dependencies=(
                        DependencyInput(
                            row["payload_manifest_artifact_id"], "payload_manifest", 0
                        ),
                        DependencyInput(
                            row["evaluation_artifact_id"], "evaluation_context", 0
                        ),
                    ),
                )
            )
        return SuiteResultEvidencePublication(research_suite_id, tuple(publications))
