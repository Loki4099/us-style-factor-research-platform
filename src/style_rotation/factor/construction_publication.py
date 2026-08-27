from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from functools import partial

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.factor.construction_index import ConstructionIndex, construction_index
from style_rotation.lineage.service import ArtifactService, DependencyInput


@dataclass(frozen=True, slots=True)
class ConstructionSnapshotPublication:
    construction_snapshot_id: uuid.UUID
    artifact_id: uuid.UUID
    construction_index_fingerprint: str
    checkpoint_policy_fingerprint: str
    definition_count: int
    reused: bool


def construction_snapshot_document(index: ConstructionIndex) -> dict[str, object]:
    return {
        "schema_version": "v0.23.construction_snapshot.v1",
        "construction_index_fingerprint": index.index_fingerprint,
        "checkpoint_policy_fingerprint": index.checkpoint_policy_fingerprint,
        "definition_count": len(index.entries),
        "graphs": {
            key: entry.graph.model_dump(mode="json")
            for key, entry in sorted(index.entries.items())
        },
    }


class ConstructionSnapshotPublicationService:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish(self) -> ConstructionSnapshotPublication:
        index = construction_index()
        document = construction_snapshot_document(index)
        with self._engine.connect() as connection:
            factor_library_artifact_id = connection.scalar(
                text(
                    "SELECT artifact_id FROM lineage.artifact WHERE "
                    "artifact_type='v023_factor_library_release' AND "
                    "artifact_key='factor_library' AND status='published' "
                    "ORDER BY version_number DESC LIMIT 1"
                )
            )
        if not isinstance(factor_library_artifact_id, uuid.UUID):
            raise LookupError("published v0.23 Factor Library release was not found")
        snapshot_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.23:construction-snapshot:{index.index_fingerprint}",
        )
        publication = ArtifactService(self._engine).publish(
            artifact_type="v023_construction_snapshot",
            artifact_key="factor_library_construction",
            version_number=1,
            semantic_payload={
                "construction_index_fingerprint": index.index_fingerprint,
                "checkpoint_policy_fingerprint": index.checkpoint_policy_fingerprint,
                "factor_library_artifact_id": str(factor_library_artifact_id),
            },
            content_payload=document,
            dependencies=(
                DependencyInput(factor_library_artifact_id, "factor_library", 0),
            ),
            reason="publish immutable v0.23 Factor construction snapshot",
            deterministic_artifact_id=True,
            draft_writer=partial(
                self._write,
                snapshot_id=snapshot_id,
                factor_library_artifact_id=factor_library_artifact_id,
                index=index,
                document=document,
            ),
        )
        return ConstructionSnapshotPublication(
            construction_snapshot_id=snapshot_id,
            artifact_id=publication.artifact_id,
            construction_index_fingerprint=index.index_fingerprint,
            checkpoint_policy_fingerprint=index.checkpoint_policy_fingerprint,
            definition_count=len(index.entries),
            reused=publication.reused,
        )

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        snapshot_id: uuid.UUID,
        factor_library_artifact_id: uuid.UUID,
        index: ConstructionIndex,
        document: dict[str, object],
    ) -> None:
        connection.execute(
            text(
                "INSERT INTO factor.v023_construction_snapshot ("
                "construction_snapshot_id,artifact_id,factor_library_artifact_id,"
                "checkpoint_policy_fingerprint,construction_index_fingerprint,"
                "snapshot_document) VALUES ("
                ":id,:artifact,:library,:policy,:index,CAST(:document AS jsonb))"
            ),
            {
                "id": snapshot_id,
                "artifact": artifact_id,
                "library": factor_library_artifact_id,
                "policy": index.checkpoint_policy_fingerprint,
                "index": index.index_fingerprint,
                "document": json.dumps(document, ensure_ascii=False),
            },
        )
