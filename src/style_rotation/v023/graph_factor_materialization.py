from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Engine, text

from style_rotation.v023.factor_library_catalog import build_factor_library_manifest
from style_rotation.v023.factor_materialization import (
    FactorMaterializationRequest,
    FactorMaterializationResult,
    FactorMaterializationService,
)
from style_rotation.v023.feature_packs import CompiledFeaturePackSelection
from style_rotation.v023.publication import publish_factor_materialization_manifest
from style_rotation.v023.signal_view_materialization import (
    SignalViewMaterializationResult,
    SignalViewMaterializationService,
    publish_graph_signal_materialization,
)
from style_rotation.v023.signal_views import CompiledSignalView


@dataclass(frozen=True, slots=True)
class GraphFactorMaterialization:
    compiled_research_graph_id: uuid.UUID
    selection_fingerprint: str
    asset_result: FactorMaterializationResult
    asset_artifact_id: uuid.UUID
    signal_result: SignalViewMaterializationResult | None
    signal_artifact_id: uuid.UUID | None


def materialize_graph_factor_selection(
    engine: Engine,
    *,
    cache_root: Path,
    compiled_research_graph_id: uuid.UUID,
    evaluation_start: date,
    evaluation_end: date,
) -> GraphFactorMaterialization | None:
    """Materialize the exact asset-axis v0.23 selection frozen in one Graph.

    Context definitions deliberately remain a separate axis and publication.  A
    mixed selection therefore fails closed until the Context binding is resolved;
    it must never be silently dropped from a Suite.
    """

    resolved = _load_graph_materialization_input(engine, compiled_research_graph_id)
    if resolved is None:
        return None
    selection, signal_views, dataset_publication_id, security_asset_pairs = resolved
    asset_ids = tuple(item[1] for item in security_asset_pairs)
    definitions = {
        item.definition_id: item
        for item in build_factor_library_manifest().definitions
    }
    context_ids = tuple(
        key
        for key in selection.ordered_definition_ids
        if definitions[key].namespace == "context"
    )
    if context_ids:
        raise ValueError(
            "v023_context_materialization_binding_required: selected Context factors "
            "must be materialized on their global axis before Suite planning"
        )
    request = FactorMaterializationRequest(
        dataset_publication_id=dataset_publication_id,
        asset_ids=asset_ids,
        asset_type=selection.asset_type,
        definition_ids=selection.ordered_definition_ids,
        evaluation_start=evaluation_start,
        evaluation_end=evaluation_end,
    )
    result = FactorMaterializationService(
        engine,
        cache_root=cache_root,
    ).materialize(request)
    publication = publish_factor_materialization_manifest(engine, result.manifest_path)
    _bind_graph_factor_materialization(
        engine,
        compiled_research_graph_id=compiled_research_graph_id,
        factor_materialization_artifact_id=publication.artifact_id,
        result=result,
    )
    signal_result: SignalViewMaterializationResult | None = None
    signal_artifact_id: uuid.UUID | None = None
    if signal_views:
        signal_result = SignalViewMaterializationService(
            cache_root=cache_root.parent / "v023_signal_view_materialization"
        ).materialize(
            result,
            ordered_definition_ids=selection.ordered_definition_ids,
            signal_views=signal_views,
            security_id_by_asset_id={
                asset_id: security_id
                for security_id, asset_id in security_asset_pairs
            },
        )
        signal_artifact_id = publish_graph_signal_materialization(
            engine,
            compiled_research_graph_id=compiled_research_graph_id,
            factor_materialization_artifact_id=publication.artifact_id,
            result=signal_result,
        )
    return GraphFactorMaterialization(
        compiled_research_graph_id=compiled_research_graph_id,
        selection_fingerprint=selection.selection_fingerprint,
        asset_result=result,
        asset_artifact_id=publication.artifact_id,
        signal_result=signal_result,
        signal_artifact_id=signal_artifact_id,
    )


def _bind_graph_factor_materialization(
    engine: Engine,
    *,
    compiled_research_graph_id: uuid.UUID,
    factor_materialization_artifact_id: uuid.UUID,
    result: FactorMaterializationResult,
) -> None:
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    requested_start = date.fromisoformat(str(manifest["evaluation_start"]))
    binding_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"bird:v0.23:graph-factor-materialization:{compiled_research_graph_id}:"
        f"{result.cache_key}",
    )
    expected = {
        "factor_materialization_artifact_id": factor_materialization_artifact_id,
        "requested_start": requested_start,
        "effective_start": result.effective_start,
        "evaluation_end": result.evaluation_end,
        "definition_count": result.definition_count,
    }
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                INSERT INTO workspace.v023_graph_factor_materialization_binding (
                  graph_factor_materialization_binding_id,compiled_research_graph_id,
                  factor_materialization_artifact_id,cache_key,requested_start,
                  effective_start,evaluation_end,definition_count
                ) VALUES (:id,:graph,:factor,:cache,:requested,:effective,:end,:count)
                ON CONFLICT (compiled_research_graph_id,cache_key) DO NOTHING
                """
            ),
            {
                "id": binding_id,
                "graph": compiled_research_graph_id,
                "factor": factor_materialization_artifact_id,
                "cache": result.cache_key,
                "requested": requested_start,
                "effective": result.effective_start,
                "end": result.evaluation_end,
                "count": result.definition_count,
            },
        )
        bound = (
            connection.execute(
                text(
                    """
                    SELECT factor_materialization_artifact_id,requested_start,
                           effective_start,evaluation_end,definition_count
                      FROM workspace.v023_graph_factor_materialization_binding
                     WHERE compiled_research_graph_id=:graph AND cache_key=:cache
                    """
                ),
                {"graph": compiled_research_graph_id, "cache": result.cache_key},
            )
            .mappings()
            .one()
        )
        if dict(bound) != expected:
            raise ValueError("Graph Factor materialization binding identity collision")


def _load_graph_materialization_input(
    engine: Engine,
    compiled_research_graph_id: uuid.UUID,
) -> tuple[
    CompiledFeaturePackSelection,
    tuple[CompiledSignalView, ...],
    uuid.UUID,
    tuple[tuple[uuid.UUID, uuid.UUID], ...],
] | None:
    with engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    """
                SELECT graph.normalized_graph,graph_artifact.status AS graph_status,
                       context_artifact.status AS context_status,
                       input.dataset_publication_id,dataset_artifact.status AS dataset_status,
                       input.security_ids
                  FROM workspace.compiled_research_graph graph
                  JOIN lineage.artifact graph_artifact
                    ON graph_artifact.artifact_id=graph.artifact_id
                  JOIN workspace.v022_compiled_execution_data_context context
                    ON context.compiled_research_graph_id=graph.compiled_research_graph_id
                  JOIN lineage.artifact context_artifact
                    ON context_artifact.artifact_id=context.artifact_id
                  JOIN workspace.v022_compiled_execution_data_input input
                    ON input.compiled_execution_data_context_id=
                       context.compiled_execution_data_context_id
                   AND input.input_key='canonical_market_bars'
                  JOIN data.dataset_publication dataset
                    ON dataset.dataset_publication_id=input.dataset_publication_id
                  JOIN lineage.artifact dataset_artifact
                    ON dataset_artifact.artifact_id=dataset.artifact_id
                 WHERE graph.compiled_research_graph_id=:graph
                """
                ),
                {"graph": compiled_research_graph_id},
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise ValueError("v023_graph_execution_context_missing")
        normalized = cast(dict[str, Any], row["normalized_graph"])
        raw_selection = normalized.get("v023_feature_selection")
        if raw_selection is None:
            return None
        if any(
            row[key] != "published"
            for key in ("graph_status", "context_status", "dataset_status")
        ):
            raise ValueError("v023_graph_materialization_lineage_unpublished")
        selection = CompiledFeaturePackSelection.model_validate(raw_selection)
        signal_views = tuple(
            CompiledSignalView.model_validate(item)
            for item in normalized.get("v023_signal_views", [])
        )
        security_ids = tuple(uuid.UUID(value) for value in row["security_ids"])
        legacy_rows = connection.execute(
            text(
                "SELECT security_id,legacy_asset_id FROM catalog.security "
                "WHERE security_id = ANY(:security_ids)"
            ),
            {"security_ids": list(security_ids)},
        ).mappings()
        legacy_by_security = {
            item["security_id"]: item["legacy_asset_id"] for item in legacy_rows
        }
    if set(legacy_by_security) != set(security_ids) or any(
        value is None for value in legacy_by_security.values()
    ):
        raise ValueError("v023_graph_asset_projection_incomplete")
    security_asset_pairs = tuple(
        (security_id, cast(uuid.UUID, legacy_by_security[security_id]))
        for security_id in security_ids
    )
    return (
        selection,
        signal_views,
        cast(uuid.UUID, row["dataset_publication_id"]),
        security_asset_pairs,
    )
