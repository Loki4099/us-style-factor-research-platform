from __future__ import annotations

import json
import uuid
from functools import partial

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.diagnostics.node_bundle import ProcessingNodeBundleResult
from style_rotation.factor.library_api import ConstructionNode
from style_rotation.lineage.service import ArtifactService, DependencyInput


class ProcessingNodeBundlePublicationService:
    """Publish one verified NodeBundle and its semantic column dictionary."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish(
        self,
        *,
        definition_id: str,
        construction_snapshot_id: uuid.UUID,
        base_factor_materialization_artifact_id: uuid.UUID,
        result: ProcessingNodeBundleResult,
    ) -> uuid.UUID:
        document = json.loads(result.manifest_path.read_text(encoding="utf-8"))
        request = document.get("request")
        if not isinstance(request, dict):
            raise ValueError("NodeBundle manifest has no request contract")
        dataset_publication_id = uuid.UUID(str(request["dataset_publication_id"]))
        with self._engine.connect() as connection:
            dependency_row = connection.execute(
                text(
                    "SELECT snapshot.artifact_id AS snapshot_artifact_id,"
                    "snapshot.construction_index_fingerprint,snapshot.snapshot_document,"
                    "base.status AS base_status,dataset.artifact_id AS dataset_artifact_id "
                    "FROM factor.v023_construction_snapshot snapshot "
                    "JOIN lineage.artifact base ON base.artifact_id=:base "
                    "JOIN data.dataset_publication dataset ON "
                    "dataset.dataset_publication_id=:dataset "
                    "WHERE snapshot.construction_snapshot_id=:snapshot"
                ),
                {
                    "snapshot": construction_snapshot_id,
                    "base": base_factor_materialization_artifact_id,
                    "dataset": dataset_publication_id,
                },
            ).mappings().one_or_none()
        if dependency_row is None or dependency_row["base_status"] != "published":
            raise LookupError("NodeBundle dependencies are not published")
        if str(request.get("construction_snapshot_fingerprint")) != str(
            dependency_row["construction_index_fingerprint"]
        ):
            raise ValueError("NodeBundle construction snapshot identity differs")
        bundle_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.23:processing-node-bundle:{result.bundle_fingerprint}",
        )
        publication = ArtifactService(self._engine).publish(
            artifact_type="v023_processing_node_bundle",
            artifact_key=result.bundle_fingerprint,
            version_number=1,
            semantic_payload={
                "bundle_fingerprint": result.bundle_fingerprint,
                "context_fingerprint": result.context_fingerprint,
                "request": request,
            },
            content_payload=document,
            dependencies=(
                DependencyInput(
                    dependency_row["snapshot_artifact_id"],
                    "construction_snapshot",
                    0,
                ),
                DependencyInput(
                    base_factor_materialization_artifact_id,
                    "factor_materialization",
                    0,
                ),
                DependencyInput(dependency_row["dataset_artifact_id"], "dataset", 0),
            ),
            reason="publish immutable v0.23 processing NodeBundle",
            deterministic_artifact_id=True,
            draft_writer=partial(
                self._write,
                bundle_id=bundle_id,
                construction_snapshot_id=construction_snapshot_id,
                base_factor_materialization_artifact_id=(
                    base_factor_materialization_artifact_id
                ),
                dataset_publication_id=dataset_publication_id,
                result=result,
                document=document,
                snapshot_document=dependency_row["snapshot_document"],
                definition_id=definition_id,
            ),
        )
        if publication.reused:
            with self._engine.connect() as connection:
                existing = connection.scalar(
                    text(
                        "SELECT processing_node_bundle_id FROM "
                        "factor.v023_processing_node_bundle WHERE artifact_id=:artifact"
                    ),
                    {"artifact": publication.artifact_id},
                )
            if not isinstance(existing, uuid.UUID):
                raise LookupError("published NodeBundle row was not found")
            return existing
        return bundle_id

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        bundle_id: uuid.UUID,
        construction_snapshot_id: uuid.UUID,
        base_factor_materialization_artifact_id: uuid.UUID,
        dataset_publication_id: uuid.UUID,
        result: ProcessingNodeBundleResult,
        document: dict[str, object],
        snapshot_document: object,
        definition_id: str,
    ) -> None:
        request = document["request"]
        assert isinstance(request, dict)
        node_set_fingerprint = sha256_hexdigest(tuple(sorted(result.node_fingerprints)))
        connection.execute(
            text(
                "INSERT INTO factor.v023_processing_node_bundle ("
                "processing_node_bundle_id,artifact_id,construction_snapshot_id,"
                "base_factor_materialization_artifact_id,dataset_publication_id,"
                "bundle_fingerprint,calculation_context_fingerprint,node_set_fingerprint,"
                "coverage_start,coverage_end,row_count,status,manifest_document) VALUES ("
                ":id,:artifact,:snapshot,:base,:dataset,:fingerprint,:context,:node_set,"
                ":start,:end,:rows,'published',CAST(:manifest AS jsonb))"
            ),
            {
                "id": bundle_id,
                "artifact": artifact_id,
                "snapshot": construction_snapshot_id,
                "base": base_factor_materialization_artifact_id,
                "dataset": dataset_publication_id,
                "fingerprint": result.bundle_fingerprint,
                "context": result.context_fingerprint,
                "node_set": node_set_fingerprint,
                "start": request["evaluation_start"],
                "end": request["evaluation_end"],
                "rows": result.row_count,
                "manifest": json.dumps(document, ensure_ascii=False),
            },
        )
        metadata = _snapshot_nodes(snapshot_document, definition_id=definition_id)
        for fingerprint in result.node_fingerprints:
            node = metadata.get(fingerprint)
            if node is None:
                raise ValueError(f"NodeBundle contains an unknown node: {fingerprint}")
            connection.execute(
                text(
                    "INSERT INTO factor.v023_processing_node_bundle_column ("
                    "processing_node_bundle_column_id,processing_node_bundle_id,"
                    "semantic_node_fingerprint,expression_fingerprint,physical_column,"
                    "operator_key,operator_semantic_version,dtype,unit,axis,known_at,"
                    "role_document) VALUES ("
                    ":id,:bundle,:node,:expression,:column,:operator,:version,:dtype,"
                    ":unit,:axis,:known_at,CAST(:roles AS jsonb))"
                ),
                {
                    "id": uuid.uuid5(
                        uuid.NAMESPACE_URL,
                        f"bird:v0.23:processing-node-bundle-column:"
                        f"{result.bundle_fingerprint}:{fingerprint}",
                    ),
                    "bundle": bundle_id,
                    "node": fingerprint,
                    "expression": node.expression_fingerprint,
                    "column": fingerprint,
                    "operator": node.operator_key,
                    "version": node.operator_semantic_version,
                    "dtype": node.dtype,
                    "unit": node.unit,
                    "axis": node.axis,
                    "known_at": node.known_at,
                    "roles": json.dumps(
                        {
                            "role": node.role,
                            "root_roles": node.root_roles,
                            "meaningful": node.meaningful,
                            "diagnostic_eligible": node.diagnostic_eligible,
                            "diagnostic_types": node.diagnostic_types,
                        },
                        ensure_ascii=False,
                    ),
                },
            )


def _snapshot_nodes(
    snapshot_document: object,
    *,
    definition_id: str,
) -> dict[str, ConstructionNode]:
    if not isinstance(snapshot_document, dict):
        raise ValueError("NodeBundle construction snapshot document is malformed")
    graphs = snapshot_document.get("graphs")
    if not isinstance(graphs, dict):
        raise ValueError("NodeBundle construction snapshot has no graphs")
    graph = graphs.get(definition_id)
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
        raise ValueError("NodeBundle definition is absent from construction snapshot")
    return {
        node.node_fingerprint: node
        for node in (ConstructionNode.model_validate(raw) for raw in graph["nodes"])
    }
