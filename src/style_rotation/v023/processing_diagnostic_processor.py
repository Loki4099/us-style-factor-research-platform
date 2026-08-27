from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal, cast

import pandas as pd
from sqlalchemy import Engine, bindparam, text

from style_rotation.data.forward_return_calculator import (
    ForwardOpen,
    calculate_forward_returns,
)
from style_rotation.data.forward_return_contracts import ForwardReturnSeed
from style_rotation.experiment.diagnostics.calculations import (
    ProcessingEdgeDiagnostic,
    ProcessingNodeDiagnosticSummary,
    calculate_processing_edge_diagnostic,
    calculate_processing_node_diagnostic,
)
from style_rotation.experiment.diagnostics.node_bundle import load_processing_node_values
from style_rotation.experiment.diagnostics.node_bundle_publication import (
    ProcessingNodeBundlePublicationService,
)
from style_rotation.factor.construction_index import ConstructionEntry, construction_entry
from style_rotation.factor.graph_materialization import resolve_context_bindings
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
    ProbeNodeSelection,
    load_factor_materialization_columns,
    load_verified_factor_materialization,
)
from style_rotation.v023.processing_diagnostic_jobs import ProcessingDiagnosticJobRecord
from style_rotation.v023.processing_diagnostic_publication import (
    ProcessingDiagnosticContext,
    ProcessingDiagnosticPublicationService,
)
from style_rotation.v023.publication import publish_factor_materialization_manifest


@dataclass(frozen=True, slots=True)
class _DiagnosticRuntimeContext:
    factor_materialization_artifact_id: uuid.UUID
    factor_cache_key: str
    dataset_publication_id: uuid.UUID
    calendar_version_id: uuid.UUID
    evaluation_cohort_version_id: uuid.UUID
    frequency: Literal["weekly", "monthly"]
    asset_type: Literal["stock", "adr", "etf", "etp"]
    security_to_asset: dict[uuid.UUID, uuid.UUID]
    asset_keys: dict[uuid.UUID, str]
    effective_start: date
    effective_end: date
    evaluation_context_fingerprint: str
    target_artifact_id: uuid.UUID
    target: ForwardReturnSeed


class ProcessingDiagnosticProcessor:
    """Compute and publish one sidecar diagnostic without touching experiment state."""

    def __init__(self, engine: Engine, *, object_root: Path) -> None:
        self._engine = engine
        self._factor_root = object_root / "artifacts" / "v023_factor_materialization"
        self._bundle_root = object_root / "artifacts" / "v023_processing_node_bundle"
        self._payload_root = object_root / "artifacts" / "v023_processing_diagnostics"

    def __call__(self, job: ProcessingDiagnosticJobRecord) -> None:
        runtime = self._context(job.result_artifact_id)
        entry = construction_entry(job.definition_id)
        graph_nodes = {item.node_fingerprint: item for item in entry.graph.nodes}
        terminal = entry.graph.stored_terminal_fingerprint
        requested = tuple(
            fingerprint
            for fingerprint in job.requested_node_fingerprints
            if fingerprint in graph_nodes
        )
        if len(requested) != len(job.requested_node_fingerprints):
            raise ValueError("diagnostic job contains nodes outside its construction snapshot")
        base = load_verified_factor_materialization(
            cache_root=self._factor_root,
            cache_key=runtime.factor_cache_key,
        )
        values: dict[str, pd.Series] = {}
        if terminal in requested:
            terminal_values = load_factor_materialization_columns(
                base,
                columns=(job.definition_id,),
            )[job.definition_id]
            values[terminal] = self._security_axis(terminal_values, runtime)

        intermediate = tuple(item for item in requested if item != terminal)
        bundle_ids: list[uuid.UUID] = []
        calculation_context_fingerprint = runtime.factor_cache_key
        if intermediate:
            is_context = entry.definition.namespace == "context"
            context_bindings = (
                resolve_context_bindings(
                    self._engine,
                    dataset_publication_id=runtime.dataset_publication_id,
                    evaluation_cohort_version_id=runtime.evaluation_cohort_version_id,
                    definition_ids=(job.definition_id,),
                    evaluation_start=runtime.effective_start,
                    evaluation_end=runtime.effective_end,
                )
                if is_context
                else None
            )
            materializer = FactorMaterializationService(
                self._engine,
                cache_root=self._factor_root,
                node_bundle_root=self._bundle_root,
            )
            probed = materializer.materialize(
                FactorMaterializationRequest(
                    dataset_publication_id=runtime.dataset_publication_id,
                    asset_ids=(
                        () if is_context else tuple(runtime.security_to_asset.values())
                    ),
                    asset_type="global_context" if is_context else runtime.asset_type,
                    definition_ids=(job.definition_id,),
                    evaluation_start=runtime.effective_start,
                    evaluation_end=runtime.effective_end,
                    probe_node_selections=(
                        ProbeNodeSelection(
                            definition_id=job.definition_id,
                            node_fingerprints=intermediate,
                        ),
                    ),
                    context_bindings=context_bindings,
                )
            )
            base_publication = publish_factor_materialization_manifest(
                self._engine,
                probed.manifest_path,
            )
            for bundle in probed.node_bundles:
                selected = tuple(
                    fingerprint
                    for fingerprint in intermediate
                    if fingerprint in bundle.node_fingerprints
                )
                if not selected:
                    continue
                loaded = load_processing_node_values(
                    bundle,
                    node_fingerprints=selected,
                )
                values.update(
                    {
                        key: (
                            self._context_security_axis(series, runtime)
                            if is_context
                            else self._security_axis(series, runtime)
                        )
                        for key, series in loaded.items()
                    }
                )
                bundle_ids.append(
                    ProcessingNodeBundlePublicationService(self._engine).publish(
                        definition_id=job.definition_id,
                        construction_snapshot_id=job.construction_snapshot_id,
                        base_factor_materialization_artifact_id=base_publication.artifact_id,
                        result=bundle,
                    )
                )
            if probed.node_bundles:
                calculation_context_fingerprint = probed.node_bundles[0].context_fingerprint

        candidate_mask, forward_returns = self._evaluation_inputs(runtime)
        completed = tuple(item for item in requested if item in values)
        summaries = tuple(
            self._summary(
                fingerprint=fingerprint,
                values=values[fingerprint],
                candidate_mask=candidate_mask,
                forward_returns=forward_returns,
                runtime=runtime,
                terminal=terminal,
                entry=entry,
            )
            for fingerprint in completed
        )
        summary_by_node = {item.node_fingerprint: item for item in summaries}
        edges: list[ProcessingEdgeDiagnostic] = []
        for edge in entry.graph.edges:
            if edge.parent_fingerprint not in values or edge.child_fingerprint not in values:
                continue
            edges.append(
                calculate_processing_edge_diagnostic(
                    parent_fingerprint=edge.parent_fingerprint,
                    child_fingerprint=edge.child_fingerprint,
                    parent_values=values[edge.parent_fingerprint],
                    child_values=values[edge.child_fingerprint],
                    parent_summary=summary_by_node[edge.parent_fingerprint],
                    child_summary=summary_by_node[edge.child_fingerprint],
                )
            )
        ProcessingDiagnosticPublicationService(
            self._engine,
            payload_root=self._payload_root,
        ).publish(
            job_id=job.job_id,
            context=ProcessingDiagnosticContext(
                result_artifact_id=job.result_artifact_id,
                construction_snapshot_id=job.construction_snapshot_id,
                definition_id=job.definition_id,
                dataset_publication_id=runtime.dataset_publication_id,
                calculation_context_fingerprint=calculation_context_fingerprint,
                evaluation_context_fingerprint=runtime.evaluation_context_fingerprint,
                frequency=runtime.frequency,
                target_artifact_id=runtime.target_artifact_id,
                metric_engine_version="v0.23.node-metrics.v1",
                coverage_start=runtime.effective_start,
                coverage_end=runtime.effective_end,
                requested_node_fingerprints=requested,
                completed_node_fingerprints=completed,
            ),
            summaries=summaries,
            edges=tuple(edges),
            bundle_ids=tuple(dict.fromkeys(bundle_ids)),
        )

    def _summary(
        self,
        *,
        fingerprint: str,
        values: pd.Series,
        candidate_mask: pd.Series,
        forward_returns: pd.Series,
        runtime: _DiagnosticRuntimeContext,
        terminal: str,
        entry: ConstructionEntry,
    ) -> ProcessingNodeDiagnosticSummary:
        construction_entry = entry
        node = next(
            item for item in construction_entry.graph.nodes if item.node_fingerprint == fingerprint
        )
        direction = None
        if fingerprint == terminal:
            direction = {"higher": 1, "lower": -1, "neutral": None}[
                construction_entry.definition.direction
            ]
        return calculate_processing_node_diagnostic(
            node_fingerprint=fingerprint,
            values=values,
            forward_returns=forward_returns,
            candidate_mask=candidate_mask,
            frequency=runtime.frequency,
            metric_family=("event" if "event_return" in node.diagnostic_types else "continuous"),
            direction=cast(Literal[-1, 1] | None, direction),
            context_constant_across_assets=(
                construction_entry.definition.namespace == "context"
            ),
        )

    def _context(self, result_artifact_id: uuid.UUID) -> _DiagnosticRuntimeContext:
        with self._engine.connect() as connection:
            row = connection.execute(
                text(_CONTEXT_SQL),
                {"result": result_artifact_id},
            ).mappings().one_or_none()
            if row is None:
                raise LookupError("diagnostic experiment context was not found")
            members = _asset_members(row["asset_context_document"])
            security_ids = tuple(members)
            mapping_rows = connection.execute(
                text(
                    "SELECT security_id,legacy_asset_id FROM catalog.security "
                    "WHERE security_id IN :ids"
                ).bindparams(bindparam("ids", expanding=True)),
                {"ids": security_ids},
            ).mappings()
            security_to_asset = {
                item["security_id"]: item["legacy_asset_id"] for item in mapping_rows
            }
        if set(security_to_asset) != set(security_ids) or any(
            item is None for item in security_to_asset.values()
        ):
            raise ValueError("diagnostic candidates lack market asset identities")
        frequency = cast(Literal["weekly", "monthly"], row["frequency"])
        target = ForwardReturnSeed(
            key=row["target_key"],
            version_number=row["target_version_number"],
            frequency=row["target_frequency"],
            decision_rule=row["decision_rule"],
            decision_time=row["decision_time"],
            execution_policy=row["execution_policy"],
            start_price=row["start_price"],
            end_price=row["end_price"],
            execution_lag_sessions=row["execution_lag_sessions"],
            overlap_policy=row["overlap_policy"],
            calendar_key=row["calendar_key"],
            included_member_roles=row["included_member_roles"],
        )
        if target.frequency != frequency:
            raise ValueError("diagnostic Suite and target frequency differ")
        return _DiagnosticRuntimeContext(
            factor_materialization_artifact_id=row["factor_artifact_id"],
            factor_cache_key=row["factor_cache_key"],
            dataset_publication_id=row["dataset_publication_id"],
            calendar_version_id=row["calendar_version_id"],
            evaluation_cohort_version_id=row["evaluation_cohort_version_id"],
            frequency=frequency,
            asset_type=row["asset_type"],
            security_to_asset=cast(dict[uuid.UUID, uuid.UUID], security_to_asset),
            asset_keys=members,
            effective_start=row["effective_start"],
            effective_end=row["effective_end"],
            evaluation_context_fingerprint=row["evaluation_data_context_fingerprint"],
            target_artifact_id=row["target_artifact_id"],
            target=target,
        )

    def _evaluation_inputs(
        self,
        runtime: _DiagnosticRuntimeContext,
    ) -> tuple[pd.Series, pd.Series]:
        with self._engine.connect() as connection:
            mask_rows = connection.execute(
                text(
                    "SELECT session.session_date,eligibility.security_id FROM "
                    "experiment.v022_evaluation_cohort_session session JOIN "
                    "experiment.v022_cohort_eligibility_interval eligibility ON "
                    "eligibility.evaluation_cohort_version_id=session.evaluation_cohort_version_id "
                    "AND session.session_date BETWEEN eligibility.effective_start AND "
                    "eligibility.effective_end WHERE session.evaluation_cohort_version_id=:cohort "
                    "AND session.session_role='evaluation' AND session.is_decision_session "
                    "AND eligibility.is_selectable AND eligibility.security_id IN :ids "
                    "AND session.session_date BETWEEN :start AND :end ORDER BY 1,2"
                ).bindparams(bindparam("ids", expanding=True)),
                {
                    "cohort": runtime.evaluation_cohort_version_id,
                    "ids": tuple(runtime.security_to_asset),
                    "start": runtime.effective_start,
                    "end": runtime.effective_end,
                },
            ).mappings().all()
            sessions = tuple(
                connection.scalars(
                    text(
                        "SELECT session_date FROM catalog.calendar_session WHERE "
                        "calendar_version_id=:calendar ORDER BY session_date"
                    ),
                    {"calendar": runtime.calendar_version_id},
                )
            )
            bars = connection.execute(
                text(
                    "SELECT asset_id,session_date,open_adj FROM data.daily_bar WHERE "
                    "dataset_publication_id=:dataset AND asset_id IN :ids ORDER BY 1,2"
                ).bindparams(bindparam("ids", expanding=True)),
                {
                    "dataset": runtime.dataset_publication_id,
                    "ids": tuple(runtime.security_to_asset.values()),
                },
            ).mappings().all()
        if not mask_rows:
            raise ValueError("diagnostic Evaluation Cohort has no candidate observations")
        candidate_by_date: dict[date, set[uuid.UUID]] = {}
        for row in mask_rows:
            candidate_by_date.setdefault(row["session_date"], set()).add(row["security_id"])
        frozen_mask = {
            key: frozenset(value) for key, value in candidate_by_date.items()
        }
        mask_index = pd.MultiIndex.from_tuples(
            [
                (str(security_id), pd.Timestamp(session_date))
                for session_date, security_ids in frozen_mask.items()
                for security_id in sorted(security_ids, key=str)
            ],
            names=["asset_id", "session_date"],
        )
        mask = pd.Series(True, index=mask_index, dtype="bool")
        security_by_asset = {
            asset_id: security_id
            for security_id, asset_id in runtime.security_to_asset.items()
        }
        opens = tuple(
            ForwardOpen(
                asset_id=security_by_asset[row["asset_id"]],
                asset_key=runtime.asset_keys[security_by_asset[row["asset_id"]]],
                session_date=row["session_date"],
                open_adj=cast(Decimal, row["open_adj"]),
            )
            for row in bars
        )
        calculation = calculate_forward_returns(
            runtime.target,
            cast(tuple[date, ...], sessions),
            opens,
            requested_start=runtime.effective_start,
            requested_end=runtime.effective_end,
            candidate_asset_ids_by_date=frozen_mask,
            allow_missing_eligible_opens=True,
        )
        target_index = pd.MultiIndex.from_tuples(
            [
                (str(item.asset_id), pd.Timestamp(item.decision_date))
                for item in calculation.points
            ],
            names=["asset_id", "session_date"],
        )
        forward_returns = pd.Series(
            [float(item.forward_return) for item in calculation.points],
            index=target_index,
            dtype="float64",
        ).sort_index()
        return mask.sort_index(), forward_returns

    @staticmethod
    def _security_axis(
        values: pd.Series,
        runtime: _DiagnosticRuntimeContext,
    ) -> pd.Series:
        security_by_asset = {
            str(asset_id): str(security_id)
            for security_id, asset_id in runtime.security_to_asset.items()
        }
        frame = values.rename("value").reset_index()
        frame["asset_id"] = frame["asset_id"].map(security_by_asset)
        if frame["asset_id"].isna().any():
            raise ValueError("Factor materialization contains an unfrozen asset")
        return frame.set_index(["asset_id", "session_date"])["value"].sort_index()

    @staticmethod
    def _context_security_axis(
        values: pd.Series,
        runtime: _DiagnosticRuntimeContext,
    ) -> pd.Series:
        frame = values.rename("value").reset_index()
        if frame["session_date"].duplicated().any():
            raise ValueError("Context node output is not unique by session")
        sessions = frame[["session_date", "value"]]
        securities = pd.DataFrame(
            {"asset_id": [str(item) for item in runtime.security_to_asset]}
        )
        expanded = sessions.merge(securities, how="cross")
        return expanded.set_index(["asset_id", "session_date"])["value"].sort_index()


def _asset_members(value: object) -> dict[uuid.UUID, str]:
    if not isinstance(value, dict) or not isinstance(value.get("members"), list):
        raise ValueError("diagnostic Asset Context has no members")
    members: dict[uuid.UUID, str] = {}
    for raw in value["members"]:
        if not isinstance(raw, dict):
            raise ValueError("diagnostic Asset Context member is malformed")
        security_id = uuid.UUID(str(raw["security_id"]))
        members[security_id] = str(raw["security_key"])
    if not members:
        raise ValueError("diagnostic Asset Context is empty")
    return members


_CONTEXT_SQL = """
SELECT result.effective_start,result.effective_end,
       result.evaluation_data_context_fingerprint,
       plan.v023_factor_materialization_artifact_id AS factor_artifact_id,
       factor.artifact_key AS factor_cache_key,graph.frequency,
       graph.normalized_graph->'factor_selection'->>'asset_type' AS asset_type,
       context.asset_context_document,input.dataset_publication_id,
       input.calendar_version_id,cohort.evaluation_cohort_version_id,
       target.artifact_id AS target_artifact_id,definition.target_key,
       target.version_number AS target_version_number,target.frequency AS target_frequency,
       target.decision_rule,target.decision_time,target.execution_policy,target.start_price,
       target.end_price,target.execution_lag_sessions,target.overlap_policy,
       target.calendar_key,target.included_member_roles
  FROM experiment.v022_portfolio_cell_runtime_result result
  JOIN experiment.v022_portfolio_cell_work_spec spec
    ON spec.graph_work_item_id=result.graph_work_item_id
  JOIN experiment.v022_suite_runtime_plan plan
    ON plan.suite_runtime_plan_id=spec.suite_runtime_plan_id
  JOIN lineage.artifact factor
    ON factor.artifact_id=plan.v023_factor_materialization_artifact_id
   AND factor.status='published'
  JOIN workspace.compiled_research_graph graph
    ON graph.compiled_research_graph_id=plan.compiled_research_graph_id
  JOIN workspace.v022_compiled_execution_data_context context
    ON context.compiled_execution_data_context_id=plan.compiled_execution_data_context_id
  JOIN workspace.v022_compiled_execution_data_input input
    ON input.compiled_execution_data_context_id=context.compiled_execution_data_context_id
   AND input.input_key='canonical_market_bars'
  JOIN experiment.v022_research_suite_evaluation_cohort_binding cohort
    ON cohort.research_suite_id=plan.research_suite_id AND cohort.frequency=graph.frequency
  JOIN data.forward_return_definition definition
    ON definition.target_key=CASE graph.frequency
       WHEN 'weekly' THEN 'weekly_next_open_to_next_open'
       ELSE 'monthly_next_open_to_next_open' END
  JOIN data.forward_return_version target
    ON target.forward_return_definition_id=definition.forward_return_definition_id
   AND target.version_number=1
 WHERE result.artifact_id=:result
"""
