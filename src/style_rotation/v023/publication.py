from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, bindparam, text

from style_rotation.lineage.service import ArtifactService, DependencyInput, PublicationResult
from style_rotation.v023.factor_library_catalog import build_factor_library_manifest
from style_rotation.v023.feature_packs import MAXIMUM_V023_MODEL_FEATURES, build_feature_packs

_CATALOG_VERSION_NUMBER = 230000


def publish_factor_library_and_packs(engine: Engine) -> tuple[PublicationResult, PublicationResult]:
    manifest = build_factor_library_manifest()
    manifest_document = manifest.model_dump(mode="json")
    library = ArtifactService(engine).publish(
        artifact_type="v023_factor_library_release",
        artifact_key="factor_library",
        version_number=_CATALOG_VERSION_NUMBER,
        semantic_payload={
            "schema_version": manifest.schema_version,
            "catalog_version": manifest.catalog_version,
            "definition_ids": tuple(item.definition_id for item in manifest.definitions),
            "expression_fingerprints": tuple(
                item.expression_fingerprint for item in manifest.definitions
            ),
        },
        content_payload=manifest_document,
        reason="publish v0.23 Factor Library release",
        deterministic_artifact_id=True,
    )
    packs = build_feature_packs()
    pack_document = {
        "schema_version": "v0.23.feature_pack_catalog.v1",
        "catalog_version": "0.23.0",
        "maximum_model_inputs": MAXIMUM_V023_MODEL_FEATURES,
        "pack_count": len(packs),
        "packs": [item.model_dump(mode="json") for item in packs],
    }
    pack_release = ArtifactService(engine).publish(
        artifact_type="v023_feature_pack_release",
        artifact_key="feature_packs",
        version_number=_CATALOG_VERSION_NUMBER,
        semantic_payload={
            "catalog_version": "0.23.0",
            "pack_keys": tuple(item.pack_key for item in packs),
            "pack_fingerprints": tuple(item.pack_fingerprint for item in packs),
        },
        content_payload=pack_document,
        dependencies=(DependencyInput(library.artifact_id, "factor_library", 0),),
        reason="publish v0.23 ordered Feature Pack release",
        deterministic_artifact_id=True,
    )
    return library, pack_release


def publish_factor_materialization_manifest(
    engine: Engine, manifest_path: Path
) -> PublicationResult:
    document = json.loads(manifest_path.read_text(encoding="utf-8"))
    cache_key = str(document.get("cache_key", ""))
    if len(cache_key) != 64 or any(character not in "0123456789abcdef" for character in cache_key):
        raise ValueError("Factor materialization manifest has an invalid cache key")
    dataset_ids = _materialization_dataset_ids(document)
    with engine.connect() as connection:
        library_id = connection.execute(
            text(
                "SELECT artifact_id FROM lineage.artifact WHERE "
                "artifact_type='v023_factor_library_release' AND "
                "artifact_key='factor_library' AND version_number=:version AND "
                "status='published'"
            ),
            {"version": _CATALOG_VERSION_NUMBER},
        ).scalar_one_or_none()
        if library_id is None:
            raise ValueError("Publish the v0.23 Factor Library before materialization evidence")
        statement = text(
            "SELECT dataset_publication_id,artifact_id FROM data.dataset_publication "
            "WHERE dataset_publication_id IN :dataset_ids"
        ).bindparams(bindparam("dataset_ids", expanding=True))
        rows = connection.execute(statement, {"dataset_ids": dataset_ids}).mappings()
        dataset_artifacts = {
            row["dataset_publication_id"]: row["artifact_id"] for row in rows
        }
        missing = set(dataset_ids).difference(dataset_artifacts)
        if missing:
            missing_text = ", ".join(sorted(map(str, missing)))
            raise ValueError(f"Materialization references unknown Datasets: {missing_text}")
        context = document.get("context_bindings")
        cohort_artifact_id = None
        if isinstance(context, dict):
            cohort_artifact_id = connection.execute(
                text(
                    "SELECT artifact_id FROM experiment.v022_evaluation_cohort_version "
                    "WHERE evaluation_cohort_version_id=:cohort"
                ),
                {"cohort": uuid.UUID(str(context["evaluation_cohort_version_id"]))},
            ).scalar_one_or_none()
            if cohort_artifact_id is None:
                raise ValueError("Materialization references an unknown Evaluation Cohort")
    dependencies: list[DependencyInput] = [
        DependencyInput(library_id, "factor_library", 0)
    ]
    dependencies.extend(
        DependencyInput(dataset_artifacts[dataset_id], "input_dataset", ordinal)
        for ordinal, dataset_id in enumerate(dataset_ids)
    )
    if isinstance(context, dict):
        dependencies.append(
            DependencyInput(
                uuid.UUID(str(context["calendar_artifact_id"])),
                "calendar_version",
                0,
            )
        )
        assert cohort_artifact_id is not None
        dependencies.append(DependencyInput(cohort_artifact_id, "evaluation_cohort", 0))
    semantic = {
        key: document[key]
        for key in (
            "schema_version",
            "cache_key",
            "dataset_publication_id",
            "asset_ids",
            "asset_type",
            "definition_ids",
            "expression_fingerprints",
            "evaluation_start",
            "evaluation_end",
            "reference_market_bindings",
            "context_bindings",
        )
    }
    return ArtifactService(engine).publish(
        artifact_type="v023_factor_materialization",
        artifact_key=cache_key,
        version_number=1,
        semantic_payload=semantic,
        content_payload=document,
        dependencies=tuple(dependencies),
        reason="publish verified v0.23 Factor materialization manifest",
        deterministic_artifact_id=True,
    )


def publication_result_document(result: PublicationResult) -> dict[str, Any]:
    payload = asdict(result)
    payload["artifact_id"] = str(result.artifact_id)
    return payload


def _materialization_dataset_ids(document: dict[str, Any]) -> tuple[uuid.UUID, ...]:
    raw_ids = [document["dataset_publication_id"]]
    raw_ids.extend(
        item["dataset_publication_id"]
        for item in document.get("reference_market_bindings", ())
    )
    context = document.get("context_bindings")
    if isinstance(context, dict):
        raw_ids.extend(
            item["dataset_publication_id"]
            for group in ("market_bindings", "rate_bindings")
            for item in context.get(group, ())
        )
    return tuple(sorted({uuid.UUID(str(value)) for value in raw_ids}, key=str))
