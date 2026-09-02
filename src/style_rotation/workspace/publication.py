from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, bindparam, text

from style_rotation.factor.feature_packs import (
    MAXIMUM_V023_MODEL_FEATURES,
    CompiledFeaturePackSelection,
    build_feature_packs,
)
from style_rotation.factor.library_api import (
    FeaturePackCompileRequest,
    compile_feature_pack_request,
)
from style_rotation.factor.library_catalog import build_factor_library_manifest
from style_rotation.lineage.service import ArtifactService, DependencyInput, PublicationResult
from style_rotation.signal.views import (
    CompiledSignalView,
    SignalViewCompileRequest,
    compile_signal_view,
)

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
        dataset_artifacts = {row["dataset_publication_id"]: row["artifact_id"] for row in rows}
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
    dependencies: list[DependencyInput] = [DependencyInput(library_id, "factor_library", 0)]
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
        activations = context.get("dataset_activations", ())
        if not isinstance(activations, list | tuple):
            raise ValueError("Materialization Context activations are malformed")
        for ordinal, activation in enumerate(activations):
            if not isinstance(activation, dict):
                raise ValueError("Materialization Context activation is malformed")
            publication_id = uuid.UUID(str(activation["dataset_publication_id"]))
            if publication_id not in dataset_artifacts:
                raise ValueError("Context activation Dataset is absent from materialization")
            dependencies.append(
                DependencyInput(
                    uuid.UUID(str(activation["activation_artifact_id"])),
                    "dataset_channel_activation",
                    ordinal,
                )
            )
            dependencies.append(
                DependencyInput(
                    uuid.UUID(str(activation["gate_artifact_id"])),
                    "dataset_gate",
                    ordinal,
                )
            )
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


def publish_compiled_feature_selection(
    engine: Engine,
    request: FeaturePackCompileRequest,
    *,
    materialization_artifact_ids: tuple[uuid.UUID, ...] = (),
) -> PublicationResult:
    selection = compile_feature_pack_request(request)
    document = _compiled_selection_document(selection.model_dump(mode="json"))
    with engine.connect() as connection:
        catalog_rows = connection.execute(
            text(
                "SELECT artifact_type,artifact_id FROM lineage.artifact WHERE "
                "artifact_type IN "
                "('v023_factor_library_release','v023_feature_pack_release') AND "
                "version_number=:version AND status='published'"
            ),
            {"version": _CATALOG_VERSION_NUMBER},
        ).mappings()
        catalog_artifacts = {row["artifact_type"]: row["artifact_id"] for row in catalog_rows}
        required_catalogs = {
            "v023_factor_library_release",
            "v023_feature_pack_release",
        }
        missing_catalogs = required_catalogs.difference(catalog_artifacts)
        if missing_catalogs:
            raise ValueError("Publish the v0.23 Factor Library and Feature Packs first")
        if materialization_artifact_ids:
            statement = text(
                "SELECT artifact_id FROM lineage.artifact WHERE artifact_id IN :ids AND "
                "artifact_type='v023_factor_materialization' AND status='published'"
            ).bindparams(bindparam("ids", expanding=True))
            published_materializations = set(
                connection.execute(
                    statement,
                    {"ids": materialization_artifact_ids},
                ).scalars()
            )
            missing_materializations = set(materialization_artifact_ids).difference(
                published_materializations
            )
            if missing_materializations:
                missing_text = ", ".join(sorted(map(str, missing_materializations)))
                raise ValueError(f"Unknown factor materialization artifacts: {missing_text}")
    dependencies = [
        DependencyInput(
            catalog_artifacts["v023_factor_library_release"],
            "factor_library",
            0,
        ),
        DependencyInput(
            catalog_artifacts["v023_feature_pack_release"],
            "feature_pack_catalog",
            0,
        ),
    ]
    dependencies.extend(
        DependencyInput(artifact_id, "factor_materialization", ordinal)
        for ordinal, artifact_id in enumerate(materialization_artifact_ids)
    )
    return ArtifactService(engine).publish(
        artifact_type="v023_compiled_feature_selection",
        artifact_key=selection.selection_fingerprint,
        version_number=1,
        semantic_payload=selection.model_dump(mode="json"),
        content_payload=document,
        dependencies=tuple(dependencies),
        reason="publish explicit v0.23 ordered research graph feature selection",
        deterministic_artifact_id=True,
    )


def publish_compiled_signal_view(
    engine: Engine,
    request: SignalViewCompileRequest,
    *,
    feature_selection_request: FeaturePackCompileRequest,
) -> PublicationResult:
    selection = compile_feature_pack_request(feature_selection_request)
    if request.asset_type != selection.asset_type:
        raise ValueError("Signal View and Feature Selection asset types must match")
    if request.definition_id not in selection.ordered_definition_ids:
        raise ValueError("Signal View source definition is absent from the Feature Selection")
    signal_view = compile_signal_view(request)
    document = _compiled_signal_view_document(signal_view, selection)
    with engine.connect() as connection:
        library_id = connection.execute(
            text(
                "SELECT artifact_id FROM lineage.artifact WHERE "
                "artifact_type='v023_factor_library_release' AND "
                "version_number=:version AND status='published'"
            ),
            {"version": _CATALOG_VERSION_NUMBER},
        ).scalar_one_or_none()
        selection_id = connection.execute(
            text(
                "SELECT artifact_id FROM lineage.artifact WHERE "
                "artifact_type='v023_compiled_feature_selection' AND "
                "artifact_key=:key AND version_number=1 AND status='published'"
            ),
            {"key": selection.selection_fingerprint},
        ).scalar_one_or_none()
    if library_id is None:
        raise ValueError("Publish the v0.23 Factor Library before Signal Views")
    if selection_id is None:
        raise ValueError("Publish the exact v0.23 Feature Selection before Signal Views")
    return ArtifactService(engine).publish(
        artifact_type="v023_compiled_signal_view",
        artifact_key=signal_view.signal_fingerprint,
        version_number=signal_view.semantic_version,
        semantic_payload=signal_view.model_dump(mode="json"),
        content_payload=document,
        dependencies=(
            DependencyInput(library_id, "factor_library", 0),
            DependencyInput(selection_id, "compiled_feature_selection", 0),
        ),
        reason="publish deterministic v0.23 Signal View",
        deterministic_artifact_id=True,
    )


def publication_result_document(result: PublicationResult) -> dict[str, Any]:
    payload = asdict(result)
    payload["artifact_id"] = str(result.artifact_id)
    return payload


def _materialization_dataset_ids(document: dict[str, Any]) -> tuple[uuid.UUID, ...]:
    raw_ids = [document["dataset_publication_id"]]
    raw_ids.extend(
        item["dataset_publication_id"] for item in document.get("reference_market_bindings", ())
    )
    context = document.get("context_bindings")
    if isinstance(context, dict):
        raw_ids.extend(
            item["dataset_publication_id"]
            for group in ("market_bindings", "rate_bindings")
            for item in context.get(group, ())
        )
    return tuple(sorted({uuid.UUID(str(value)) for value in raw_ids}, key=str))


def _compiled_selection_document(selection: dict[str, Any]) -> dict[str, Any]:
    manifest = build_factor_library_manifest()
    definitions = {item.definition_id: item for item in manifest.definitions}
    ordered_ids = tuple(selection["ordered_definition_ids"])
    occurrences = tuple(selection["ordered_stage3_occurrences"])
    if len(ordered_ids) != len(occurrences):
        raise ValueError("Compiled feature selection occurrence count mismatch")
    return {
        "schema_version": "v0.23.compiled_feature_selection.v1",
        "catalog_version": manifest.catalog_version,
        "selection": selection,
        "ordered_feature_versions": [
            {
                "ordinal": ordinal,
                "definition_id": definition_id,
                "expression_fingerprint": definitions[definition_id].expression_fingerprint,
                "stage3_occurrence": occurrences[ordinal],
            }
            for ordinal, definition_id in enumerate(ordered_ids)
        ],
    }


def _compiled_signal_view_document(
    signal_view: CompiledSignalView,
    selection: CompiledFeaturePackSelection,
) -> dict[str, Any]:
    source_ordinal = selection.ordered_definition_ids.index(signal_view.source_definition_id)
    return {
        "schema_version": "v0.23.compiled_signal_view.v1",
        "signal_view": signal_view.model_dump(mode="json"),
        "feature_selection_fingerprint": selection.selection_fingerprint,
        "source_feature": {
            "ordinal": source_ordinal,
            "definition_id": signal_view.source_definition_id,
            "expression_fingerprint": signal_view.source_expression_fingerprint,
            "stage3_occurrence": selection.ordered_stage3_occurrences[source_ordinal],
        },
    }
