# ruff: noqa: E501
from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from functools import partial
from typing import Any, Literal, cast

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection, RowMapping

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.lineage.service import ArtifactService, DependencyInput


@dataclass(frozen=True, slots=True)
class ConfigurationSnapshotPublication:
    configuration_snapshot_id: uuid.UUID
    artifact_id: uuid.UUID
    configuration_fingerprint: str
    semantic_identity_document: dict[str, Any]
    provenance_document: dict[str, Any]
    display_document: dict[str, Any]
    reused: bool


EvidenceClass = Literal[
    "walk_forward_backtest",
    "locked_historical_test",
    "prospective_oos",
]


@dataclass(frozen=True, slots=True, order=True)
class PanelObservation:
    decision_session: date
    asset_key: str


@dataclass(frozen=True, slots=True)
class CommonPanelPublication:
    common_evaluation_panel_id: uuid.UUID
    artifact_id: uuid.UUID
    panel_fingerprint: str
    evidence_class: EvidenceClass
    observations: tuple[PanelObservation, ...]
    panel_document: dict[str, Any]
    reused: bool


@dataclass(frozen=True, slots=True)
class ResultEvidencePublication:
    result_evidence_snapshot_id: uuid.UUID
    artifact_id: uuid.UUID
    evidence_fingerprint: str
    result_artifact_id: uuid.UUID
    configuration_snapshot_id: uuid.UUID
    common_evaluation_panel_id: uuid.UUID | None
    evidence_class: EvidenceClass
    evidence_document: dict[str, Any]
    quality_document: dict[str, Any]
    reused: bool


class ConfigurationSnapshotService:
    """Publish the immutable UI/research identity for one compiled branch."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish(
        self,
        *,
        compiled_strategy_branch_id: uuid.UUID,
        execution_policy_document: dict[str, Any],
        provenance_document: dict[str, Any],
    ) -> ConfigurationSnapshotPublication:
        with self._engine.connect() as connection:
            branch = _branch(connection, compiled_strategy_branch_id)
            direct_inputs = _direct_inputs(connection, compiled_strategy_branch_id)
        semantic = _semantic_document(branch, direct_inputs, execution_policy_document)
        fingerprint = sha256_hexdigest(semantic)
        existing = self._existing(fingerprint)
        if existing is not None:
            return existing
        if branch["strategy_parameter_preset_version_id"] is None:
            raise ValueError(
                "New Configuration Snapshots require an exact Strategy "
                "Parameter Preset binding"
            )
        display = _display_document(branch, direct_inputs)
        snapshot_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.22:research-configuration:{fingerprint}",
        )
        dependencies = [
            DependencyInput(cast(uuid.UUID, branch["graph_artifact_id"]), "compiled_graph", 0)
        ]
        if branch["strategy_parameter_preset_artifact_id"] is not None:
            dependencies.append(
                DependencyInput(
                    cast(uuid.UUID, branch["strategy_parameter_preset_artifact_id"]),
                    "strategy_parameter_preset",
                    0,
                )
            )
        publication = ArtifactService(self._engine).publish(
            artifact_type="v022_research_configuration_snapshot",
            artifact_key=fingerprint,
            version_number=1,
            semantic_payload=semantic,
            content_payload={
                "semantic_identity_document": semantic,
                "provenance_document": provenance_document,
                "display_document": display,
            },
            dependencies=tuple(dependencies),
            reason="publish immutable v0.22 Research Configuration Snapshot",
            draft_writer=partial(
                self._write,
                snapshot_id=snapshot_id,
                branch=branch,
                direct_inputs=direct_inputs,
                fingerprint=fingerprint,
                semantic=semantic,
                provenance=provenance_document,
                display=display,
            ),
        )
        if publication.reused:
            frozen = self._existing(fingerprint)
            if frozen is None:
                raise ValueError("Reused Configuration Artifact has no Snapshot row")
            return frozen
        return ConfigurationSnapshotPublication(
            snapshot_id,
            publication.artifact_id,
            fingerprint,
            semantic,
            provenance_document,
            display,
            publication.reused,
        )

    def _existing(self, fingerprint: str) -> ConfigurationSnapshotPublication | None:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT snapshot.*,artifact.status FROM "
                        "experiment.v022_research_configuration_snapshot snapshot "
                        "JOIN lineage.artifact artifact ON artifact.artifact_id=snapshot.artifact_id "
                        "WHERE snapshot.configuration_fingerprint=:fingerprint"
                    ),
                    {"fingerprint": fingerprint},
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return None
        if row["status"] != "published":
            raise ValueError("Research Configuration Snapshot Artifact is not published")
        return ConfigurationSnapshotPublication(
            row["configuration_snapshot_id"],
            row["artifact_id"],
            row["configuration_fingerprint"],
            cast(dict[str, Any], row["semantic_identity_document"]),
            cast(dict[str, Any], row["provenance_document"]),
            cast(dict[str, Any], row["display_document"]),
            True,
        )

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        snapshot_id: uuid.UUID,
        branch: RowMapping,
        direct_inputs: tuple[RowMapping, ...],
        fingerprint: str,
        semantic: dict[str, Any],
        provenance: dict[str, Any],
        display: dict[str, Any],
    ) -> None:
        connection.execute(
            text(
                """
                INSERT INTO experiment.v022_research_configuration_snapshot (
                  configuration_snapshot_id,artifact_id,compiled_research_graph_id,
                  compiled_strategy_branch_id,configuration_fingerprint,
                  semantic_identity_document,provenance_document,display_document
                ) VALUES (:id,:artifact,:graph,:branch,:fingerprint,CAST(:semantic AS jsonb),
                          CAST(:provenance AS jsonb),CAST(:display AS jsonb))
                """
            ),
            {
                "id": snapshot_id,
                "artifact": artifact_id,
                "graph": branch["compiled_research_graph_id"],
                "branch": branch["compiled_strategy_branch_id"],
                "fingerprint": fingerprint,
                "semantic": _json(semantic),
                "provenance": _json(provenance),
                "display": _json(display),
            },
        )
        for item in direct_inputs:
            connection.execute(
                text(
                    """
                    INSERT INTO experiment.v022_configuration_direct_input (
                      configuration_snapshot_id,ordinal,compiled_feature_occurrence_id,
                      display_document
                    ) VALUES (:snapshot,:ordinal,:occurrence,CAST(:display AS jsonb))
                    """
                ),
                {
                    "snapshot": snapshot_id,
                    "ordinal": item["ordinal"],
                    "occurrence": item["compiled_feature_occurrence_id"],
                    "display": _json(_input_display(item)),
                },
            )


class CommonEvaluationPanelService:
    """Publish one exact ordered evaluation mask; never infer panel overlap at query time."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish(
        self,
        *,
        evidence_class: EvidenceClass,
        observations: Sequence[PanelObservation],
        panel_document: dict[str, Any],
        dependencies: tuple[DependencyInput, ...] = (),
    ) -> CommonPanelPublication:
        members = tuple(observations)
        _validate_evidence_class(evidence_class)
        if not members:
            raise ValueError("Common Evaluation Panel cannot be empty")
        if any(not item.asset_key.strip() for item in members):
            raise ValueError("Common Evaluation Panel asset_key cannot be empty")
        if members != tuple(sorted(members)):
            raise ValueError("Common Evaluation Panel observations must use canonical order")
        if len(members) != len(set(members)):
            raise ValueError("Common Evaluation Panel observations must be unique")
        semantic = {
            "contract_version": "v0.22.0",
            "evidence_class": evidence_class,
            "panel_document": panel_document,
            "observations": [
                {
                    "decision_session": item.decision_session.isoformat(),
                    "asset_key": item.asset_key,
                }
                for item in members
            ],
        }
        fingerprint = sha256_hexdigest(semantic)
        existing = self._existing(fingerprint)
        if existing is not None:
            return existing
        panel_id = uuid.uuid5(uuid.NAMESPACE_URL, f"bird:v0.22:common-panel:{fingerprint}")
        publication = ArtifactService(self._engine).publish(
            artifact_type="v022_common_evaluation_panel",
            artifact_key=fingerprint,
            version_number=1,
            semantic_payload=semantic,
            content_payload=semantic,
            dependencies=dependencies,
            reason="publish immutable v0.22 Common Evaluation Panel",
            draft_writer=partial(
                self._write,
                panel_id=panel_id,
                fingerprint=fingerprint,
                evidence_class=evidence_class,
                observations=members,
                panel_document=panel_document,
            ),
        )
        if publication.reused:
            frozen = self._existing(fingerprint)
            if frozen is None:
                raise ValueError("Reused Common Panel Artifact has no Panel row")
            return frozen
        return CommonPanelPublication(
            panel_id,
            publication.artifact_id,
            fingerprint,
            evidence_class,
            members,
            panel_document,
            False,
        )

    def _existing(self, fingerprint: str) -> CommonPanelPublication | None:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT panel.*,artifact.status FROM experiment.v022_common_evaluation_panel panel "
                        "JOIN lineage.artifact artifact ON artifact.artifact_id=panel.artifact_id "
                        "WHERE panel.panel_fingerprint=:fingerprint"
                    ),
                    {"fingerprint": fingerprint},
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            observations = tuple(
                PanelObservation(item["decision_session"], item["asset_key"])
                for item in connection.execute(
                    text(
                        "SELECT decision_session,asset_key FROM "
                        "experiment.v022_common_evaluation_panel_member "
                        "WHERE common_evaluation_panel_id=:panel ORDER BY ordinal"
                    ),
                    {"panel": row["common_evaluation_panel_id"]},
                ).mappings()
            )
        if row["status"] != "published":
            raise ValueError("Common Evaluation Panel Artifact is not published")
        return CommonPanelPublication(
            row["common_evaluation_panel_id"],
            row["artifact_id"],
            row["panel_fingerprint"],
            cast(EvidenceClass, row["evidence_class"]),
            observations,
            cast(dict[str, Any], row["panel_document"]),
            True,
        )

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        panel_id: uuid.UUID,
        fingerprint: str,
        evidence_class: EvidenceClass,
        observations: tuple[PanelObservation, ...],
        panel_document: dict[str, Any],
    ) -> None:
        connection.execute(
            text(
                """
                INSERT INTO experiment.v022_common_evaluation_panel (
                  common_evaluation_panel_id,artifact_id,panel_fingerprint,evidence_class,
                  observation_count,panel_document
                ) VALUES (:id,:artifact,:fingerprint,:evidence_class,:count,CAST(:document AS jsonb))
                """
            ),
            {
                "id": panel_id,
                "artifact": artifact_id,
                "fingerprint": fingerprint,
                "evidence_class": evidence_class,
                "count": len(observations),
                "document": _json(panel_document),
            },
        )
        for ordinal, item in enumerate(observations):
            connection.execute(
                text(
                    "INSERT INTO experiment.v022_common_evaluation_panel_member "
                    "(common_evaluation_panel_id,ordinal,decision_session,asset_key) "
                    "VALUES (:panel,:ordinal,:session,:asset)"
                ),
                {
                    "panel": panel_id,
                    "ordinal": ordinal,
                    "session": item.decision_session,
                    "asset": item.asset_key,
                },
            )


class ResultEvidenceService:
    """Bind selected configuration identity to exact resolved runtime evidence."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish(
        self,
        *,
        result_artifact_id: uuid.UUID,
        configuration_snapshot_id: uuid.UUID,
        evidence_class: EvidenceClass,
        evidence_document: dict[str, Any],
        quality_document: dict[str, Any],
        common_evaluation_panel_id: uuid.UUID | None = None,
        runtime_dependencies: tuple[DependencyInput, ...] = (),
    ) -> ResultEvidencePublication:
        _validate_evidence_class(evidence_class)
        with self._engine.connect() as connection:
            result = _published_artifact(connection, result_artifact_id, "Result")
            configuration = _configuration_identity(connection, configuration_snapshot_id)
            panel = (
                _panel_identity(connection, common_evaluation_panel_id)
                if common_evaluation_panel_id is not None
                else None
            )
            runtime = tuple(
                (
                    item,
                    _published_artifact(connection, item.artifact_id, "Runtime dependency"),
                )
                for item in runtime_dependencies
            )
        if panel is not None and panel["evidence_class"] != evidence_class:
            raise ValueError("Result Evidence and Common Panel evidence classes differ")
        semantic = {
            "contract_version": "v0.22.0",
            "result_semantic_fingerprint": result["semantic_fingerprint"],
            "configuration_fingerprint": configuration["configuration_fingerprint"],
            "common_evaluation_panel_fingerprint": (
                panel["panel_fingerprint"] if panel is not None else None
            ),
            "evidence_class": evidence_class,
            "evidence_document": evidence_document,
            "quality_document": quality_document,
            "runtime_dependencies": [
                {
                    "role": item.role,
                    "ordinal": item.ordinal,
                    "semantic_fingerprint": artifact["semantic_fingerprint"],
                }
                for item, artifact in runtime
            ],
        }
        fingerprint = sha256_hexdigest(semantic)
        existing = self._existing(result_artifact_id)
        if existing is not None:
            if existing.evidence_fingerprint != fingerprint:
                raise ValueError("Result Artifact is already bound to different Evidence")
            return existing
        evidence_id = uuid.uuid5(uuid.NAMESPACE_URL, f"bird:v0.22:result-evidence:{fingerprint}")
        dependencies = (
            DependencyInput(result_artifact_id, "result", 0),
            DependencyInput(configuration["artifact_id"], "configuration", 0),
            *(
                (DependencyInput(panel["artifact_id"], "common_panel", 0),)
                if panel is not None
                else ()
            ),
            *runtime_dependencies,
        )
        publication = ArtifactService(self._engine).publish(
            artifact_type="v022_result_evidence_snapshot",
            artifact_key=fingerprint,
            version_number=1,
            semantic_payload=semantic,
            content_payload=semantic,
            dependencies=dependencies,
            reason="publish immutable v0.22 Result Evidence Snapshot",
            draft_writer=partial(
                self._write,
                evidence_id=evidence_id,
                result_artifact_id=result_artifact_id,
                configuration_snapshot_id=configuration_snapshot_id,
                common_evaluation_panel_id=common_evaluation_panel_id,
                evidence_class=evidence_class,
                fingerprint=fingerprint,
                evidence_document=evidence_document,
                quality_document=quality_document,
            ),
        )
        if publication.reused:
            frozen = self._existing(result_artifact_id)
            if frozen is None:
                raise ValueError("Reused Result Evidence Artifact has no Evidence row")
            return frozen
        return ResultEvidencePublication(
            evidence_id,
            publication.artifact_id,
            fingerprint,
            result_artifact_id,
            configuration_snapshot_id,
            common_evaluation_panel_id,
            evidence_class,
            evidence_document,
            quality_document,
            False,
        )

    def _existing(self, result_artifact_id: uuid.UUID) -> ResultEvidencePublication | None:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT evidence.*,artifact.status FROM "
                        "experiment.v022_result_evidence_snapshot evidence "
                        "JOIN lineage.artifact artifact ON artifact.artifact_id=evidence.artifact_id "
                        "WHERE evidence.result_artifact_id=:result"
                    ),
                    {"result": result_artifact_id},
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return None
        if row["status"] != "published":
            raise ValueError("Result Evidence Snapshot Artifact is not published")
        return ResultEvidencePublication(
            row["result_evidence_snapshot_id"],
            row["artifact_id"],
            row["evidence_fingerprint"],
            row["result_artifact_id"],
            row["configuration_snapshot_id"],
            row["common_evaluation_panel_id"],
            cast(EvidenceClass, row["evidence_class"]),
            cast(dict[str, Any], row["evidence_document"]),
            cast(dict[str, Any], row["quality_document"]),
            True,
        )

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        evidence_id: uuid.UUID,
        result_artifact_id: uuid.UUID,
        configuration_snapshot_id: uuid.UUID,
        common_evaluation_panel_id: uuid.UUID | None,
        evidence_class: EvidenceClass,
        fingerprint: str,
        evidence_document: dict[str, Any],
        quality_document: dict[str, Any],
    ) -> None:
        connection.execute(
            text(
                """
                INSERT INTO experiment.v022_result_evidence_snapshot (
                  result_evidence_snapshot_id,artifact_id,result_artifact_id,
                  configuration_snapshot_id,common_evaluation_panel_id,evidence_class,
                  evidence_fingerprint,evidence_document,quality_document
                ) VALUES (:id,:artifact,:result,:configuration,:panel,:evidence_class,
                          :fingerprint,CAST(:evidence AS jsonb),CAST(:quality AS jsonb))
                """
            ),
            {
                "id": evidence_id,
                "artifact": artifact_id,
                "result": result_artifact_id,
                "configuration": configuration_snapshot_id,
                "panel": common_evaluation_panel_id,
                "evidence_class": evidence_class,
                "fingerprint": fingerprint,
                "evidence": _json(evidence_document),
                "quality": _json(quality_document),
            },
        )


def _branch(connection: Connection, branch_id: uuid.UUID) -> RowMapping:
    row = (
        connection.execute(
            text(
                """
                SELECT branch.*,graph.graph_fingerprint,graph.artifact_id AS graph_artifact_id,
                       graph.asset_context_fingerprint,graph.resolved_data_binding_fingerprint,
                       graph.frequency,aggregation.aggregation_version_id,
                       aggregation.parameter_preset_version_id,aggregation.target_version_id,
                       aggregation.training_preset_version_id,aggregation.instance_fingerprint,
                       av.version_number AS aggregation_version_number,av.execution_mode,
                       av.version_fingerprint AS aggregation_version_fingerprint,
                       af.family_key AS aggregation_family_key,af.name AS aggregation_name,
                       sv.version_number AS strategy_version_number,
                       sv.version_fingerprint AS strategy_version_fingerprint,
                       sf.family_key AS strategy_family_key,sf.name AS strategy_name,
                       svar.variant_key AS strategy_variant_key,svar.parameters AS strategy_parameters,
                       sv.schedule_policy,sv.execution_policy,
                       preset_binding.strategy_parameter_preset_version_id,
                       preset_binding.parameter_fingerprint AS strategy_parameter_fingerprint,
                       preset_binding.resolved_parameters AS resolved_strategy_parameters,
                       preset_version.version_number AS strategy_parameter_preset_version_number,
                       preset_version.artifact_id AS strategy_parameter_preset_artifact_id,
                       preset_definition.preset_key AS strategy_parameter_preset_key,
                       preset_definition.name AS strategy_parameter_preset_name,
                       dv.version_number AS defense_version_number,
                       dv.version_fingerprint AS defense_version_fingerprint,
                       df.family_key AS defense_family_key,df.name AS defense_name,
                       dvar.variant_key AS defense_variant_key,dvar.parameters AS defense_parameters,
                       dv.input_policy AS defense_input_policy,
                       dv.allocation_policy AS defense_allocation_policy
                  FROM strategy.v022_compiled_strategy_branch branch
                  JOIN workspace.compiled_research_graph graph
                    ON graph.compiled_research_graph_id=branch.compiled_research_graph_id
                  JOIN workspace.compiled_aggregation_instance aggregation
                    ON aggregation.compiled_aggregation_instance_id=branch.compiled_aggregation_instance_id
                  JOIN aggregation.aggregation_version av
                    ON av.aggregation_version_id=aggregation.aggregation_version_id
                  JOIN aggregation.aggregation_family af
                    ON af.aggregation_family_id=av.aggregation_family_id
                  JOIN strategy.v022_strategy_version sv
                    ON sv.strategy_version_id=branch.strategy_version_id
                  JOIN strategy.v022_strategy_variant svar
                    ON svar.strategy_variant_id=sv.strategy_variant_id
                  JOIN strategy.v022_strategy_family sf
                    ON sf.strategy_family_id=svar.strategy_family_id
                  LEFT JOIN strategy.v022_compiled_strategy_branch_preset_binding preset_binding
                    ON preset_binding.compiled_strategy_branch_id=
                       branch.compiled_strategy_branch_id
                  LEFT JOIN strategy.v022_strategy_parameter_preset_version preset_version
                    ON preset_version.strategy_parameter_preset_version_id=
                       preset_binding.strategy_parameter_preset_version_id
                  LEFT JOIN strategy.v022_strategy_parameter_preset_definition preset_definition
                    ON preset_definition.strategy_parameter_preset_definition_id=
                       preset_version.strategy_parameter_preset_definition_id
                  LEFT JOIN defense.defense_version dv
                    ON dv.defense_version_id=branch.defense_version_id
                  LEFT JOIN defense.defense_variant dvar
                    ON dvar.defense_variant_id=dv.defense_variant_id
                  LEFT JOIN defense.defense_family df
                    ON df.defense_family_id=dvar.defense_family_id
                 WHERE branch.compiled_strategy_branch_id=:branch
                """
            ),
            {"branch": branch_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise LookupError(f"Compiled Strategy Branch not found: {branch_id}")
    return row


def _direct_inputs(connection: Connection, branch_id: uuid.UUID) -> tuple[RowMapping, ...]:
    return tuple(
        connection.execute(
            text(
                """
                SELECT input.ordinal,occurrence.compiled_feature_occurrence_id,
                       occurrence.feature_version_id,occurrence.stage_no,occurrence.production_kind,
                       occurrence.output_port_key,occurrence.source_occurrence_id,
                       fv.version_number,fv.origin_stage,fv.version_fingerprint,
                       variant.variant_key,variant.parameters,family.family_key,family.name,
                       contract.payload_contract_version_id,contract.version_number AS contract_version_number,
                       contract.schema_fingerprint,contract_family.contract_key
                  FROM strategy.v022_compiled_strategy_branch branch
                  JOIN workspace.compiled_aggregation_input input
                    ON input.compiled_aggregation_instance_id=branch.compiled_aggregation_instance_id
                  JOIN workspace.compiled_feature_occurrence occurrence
                    ON occurrence.compiled_feature_occurrence_id=input.compiled_feature_occurrence_id
                  JOIN processing.feature_version fv ON fv.feature_version_id=occurrence.feature_version_id
                  JOIN processing.feature_variant variant ON variant.feature_variant_id=fv.feature_variant_id
                  JOIN processing.feature_family family ON family.feature_family_id=variant.feature_family_id
                  JOIN data.payload_contract_version contract
                    ON contract.payload_contract_version_id=fv.payload_contract_version_id
                  JOIN data.payload_contract_family contract_family
                    ON contract_family.payload_contract_family_id=contract.payload_contract_family_id
                 WHERE branch.compiled_strategy_branch_id=:branch
                 ORDER BY input.ordinal
                """
            ),
            {"branch": branch_id},
        ).mappings()
    )


def _semantic_document(
    branch: RowMapping,
    inputs: tuple[RowMapping, ...],
    execution_policy: dict[str, Any],
) -> dict[str, Any]:
    strategy = {
        "family_key": branch["strategy_family_key"],
        "variant_key": branch["strategy_variant_key"],
        "version_id": str(branch["strategy_version_id"]),
        "version_fingerprint": branch["strategy_version_fingerprint"],
        "parameters": branch["strategy_parameters"],
        "schedule_policy": branch["schedule_policy"],
        "execution_policy": branch["execution_policy"],
    }
    if branch["strategy_parameter_preset_version_id"] is not None:
        strategy["variant_parameter_domain"] = strategy.pop("parameters")
        strategy["parameter_preset"] = {
            "preset_key": branch["strategy_parameter_preset_key"],
            "version_id": str(branch["strategy_parameter_preset_version_id"]),
            "version_number": branch[
                "strategy_parameter_preset_version_number"
            ],
            "parameter_fingerprint": branch["strategy_parameter_fingerprint"],
            "resolved_parameters": branch["resolved_strategy_parameters"],
        }
    return {
        "contract_version": "v0.22.0",
        "compiled_graph_fingerprint": branch["graph_fingerprint"],
        "asset_context_fingerprint": branch["asset_context_fingerprint"],
        "resolved_data_binding_fingerprint": branch["resolved_data_binding_fingerprint"],
        "frequency": branch["frequency"],
        "aggregation": {
            "family_key": branch["aggregation_family_key"],
            "version_id": str(branch["aggregation_version_id"]),
            "version_fingerprint": branch["aggregation_version_fingerprint"],
            "instance_fingerprint": branch["instance_fingerprint"],
            "execution_mode": branch["execution_mode"],
            "parameter_preset_version_id": _uuid(branch["parameter_preset_version_id"]),
            "target_version_id": _uuid(branch["target_version_id"]),
            "training_preset_version_id": _uuid(branch["training_preset_version_id"]),
        },
        "direct_inputs": [_input_semantic(item) for item in inputs],
        "strategy": strategy,
        "defense": (
            None
            if branch["defense_version_id"] is None
            else {
                "family_key": branch["defense_family_key"],
                "variant_key": branch["defense_variant_key"],
                "version_id": str(branch["defense_version_id"]),
                "version_fingerprint": branch["defense_version_fingerprint"],
                "parameters": branch["defense_parameters"],
                "input_policy": branch["defense_input_policy"],
                "allocation_policy": branch["defense_allocation_policy"],
            }
        ),
        "execution_policy": execution_policy,
    }


def _display_document(branch: RowMapping, inputs: tuple[RowMapping, ...]) -> dict[str, Any]:
    strategy = {
        "name": branch["strategy_name"],
        "family_key": branch["strategy_family_key"],
        "variant_key": branch["strategy_variant_key"],
        "version_number": branch["strategy_version_number"],
    }
    if branch["strategy_parameter_preset_version_id"] is not None:
        strategy["parameter_preset"] = {
            "name": branch["strategy_parameter_preset_name"],
            "preset_key": branch["strategy_parameter_preset_key"],
            "version_number": branch[
                "strategy_parameter_preset_version_number"
            ],
            "parameters": branch["resolved_strategy_parameters"],
        }
    return {
        "aggregation": {
            "name": branch["aggregation_name"],
            "family_key": branch["aggregation_family_key"],
            "version_number": branch["aggregation_version_number"],
        },
        "direct_inputs": [_input_display(item) for item in inputs],
        "strategy": strategy,
        "defense": (
            {"name": "No defense", "none": True}
            if branch["defense_version_id"] is None
            else {
                "name": branch["defense_name"],
                "family_key": branch["defense_family_key"],
                "variant_key": branch["defense_variant_key"],
                "version_number": branch["defense_version_number"],
                "none": False,
            }
        ),
    }


def _input_semantic(item: RowMapping) -> dict[str, Any]:
    return {
        "ordinal": item["ordinal"],
        "compiled_feature_occurrence_id": str(item["compiled_feature_occurrence_id"]),
        "feature_version_id": str(item["feature_version_id"]),
        "feature_version_fingerprint": item["version_fingerprint"],
        "family_key": item["family_key"],
        "variant_key": item["variant_key"],
        "stage_no": item["stage_no"],
        "origin_stage": item["origin_stage"],
        "production_kind": item["production_kind"],
        "output_port_key": item["output_port_key"],
        "source_occurrence_id": _uuid(item["source_occurrence_id"]),
        "payload_contract_version_id": str(item["payload_contract_version_id"]),
        "payload_contract_fingerprint": item["schema_fingerprint"],
    }


def _input_display(item: RowMapping) -> dict[str, Any]:
    return {
        "name": item["name"],
        "family_key": item["family_key"],
        "variant_key": item["variant_key"],
        "parameters": item["parameters"],
        "feature_version_number": item["version_number"],
        "payload_contract_key": item["contract_key"],
        "payload_contract_version": item["contract_version_number"],
    }


def _published_artifact(
    connection: Connection,
    artifact_id: uuid.UUID,
    label: str,
) -> RowMapping:
    row = (
        connection.execute(
            text(
                "SELECT artifact_id,status,semantic_fingerprint,content_hash "
                "FROM lineage.artifact WHERE artifact_id=:artifact"
            ),
            {"artifact": artifact_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise LookupError(f"{label} Artifact not found: {artifact_id}")
    if row["status"] != "published":
        raise ValueError(f"{label} Artifact must be published")
    return row


def _configuration_identity(connection: Connection, snapshot_id: uuid.UUID) -> RowMapping:
    row = (
        connection.execute(
            text(
                "SELECT snapshot.configuration_snapshot_id,snapshot.artifact_id,"
                "snapshot.configuration_fingerprint,artifact.status "
                "FROM experiment.v022_research_configuration_snapshot snapshot "
                "JOIN lineage.artifact artifact ON artifact.artifact_id=snapshot.artifact_id "
                "WHERE snapshot.configuration_snapshot_id=:snapshot"
            ),
            {"snapshot": snapshot_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise LookupError(f"Research Configuration Snapshot not found: {snapshot_id}")
    if row["status"] != "published":
        raise ValueError("Research Configuration Snapshot must be published")
    return row


def _panel_identity(connection: Connection, panel_id: uuid.UUID) -> RowMapping:
    row = (
        connection.execute(
            text(
                "SELECT panel.common_evaluation_panel_id,panel.artifact_id,"
                "panel.panel_fingerprint,panel.evidence_class,artifact.status "
                "FROM experiment.v022_common_evaluation_panel panel "
                "JOIN lineage.artifact artifact ON artifact.artifact_id=panel.artifact_id "
                "WHERE panel.common_evaluation_panel_id=:panel"
            ),
            {"panel": panel_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise LookupError(f"Common Evaluation Panel not found: {panel_id}")
    if row["status"] != "published":
        raise ValueError("Common Evaluation Panel must be published")
    return row


def _validate_evidence_class(value: str) -> None:
    if value not in {
        "walk_forward_backtest",
        "locked_historical_test",
        "prospective_oos",
    }:
        raise ValueError(f"Unsupported Evidence Class: {value}")


def _uuid(value: object) -> str | None:
    return str(value) if value is not None else None


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
