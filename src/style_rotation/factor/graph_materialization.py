from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast

import pandas as pd
from sqlalchemy import Engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.context_input_adapter import ContextMarketBinding, ContextRateBinding
from style_rotation.factor.feature_packs import CompiledFeaturePackSelection
from style_rotation.factor.library_catalog import build_factor_library_manifest
from style_rotation.factor.materialization import (
    ContextMaterializationBindings,
    FactorMaterializationRequest,
    FactorMaterializationResult,
    FactorMaterializationService,
)
from style_rotation.signal.materialization import (
    SignalViewMaterializationResult,
    SignalViewMaterializationService,
    publish_graph_signal_materialization,
)
from style_rotation.signal.views import CompiledSignalView
from style_rotation.workspace.publication import publish_factor_materialization_manifest


@dataclass(frozen=True, slots=True)
class GraphFactorMaterialization:
    compiled_research_graph_id: uuid.UUID
    selection_fingerprint: str
    asset_result: FactorMaterializationResult
    asset_artifact_id: uuid.UUID
    context_result: FactorMaterializationResult | None
    context_artifact_id: uuid.UUID | None
    signal_result: SignalViewMaterializationResult | None
    signal_artifact_id: uuid.UUID | None


def materialize_graph_factor_selection(
    engine: Engine,
    *,
    cache_root: Path,
    compiled_research_graph_id: uuid.UUID,
    evaluation_start: date,
    evaluation_end: date,
    evaluation_cohort_version_id: uuid.UUID | None = None,
    product_input_snapshot_id: uuid.UUID | None = None,
) -> GraphFactorMaterialization | None:
    """Materialize a frozen v0.23 selection without mixing its source axes.

    Asset Factors and Market Context are evaluated independently.  Context is
    then explicitly broadcast onto the asset panel using the frozen Graph
    universe; the combined, ordered payload is the only artifact bound to the
    Suite.  No cross-session fill is performed.
    """

    resolved = _load_graph_materialization_input(
        engine,
        compiled_research_graph_id,
        product_input_snapshot_id=product_input_snapshot_id,
    )
    if resolved is None:
        return None
    selection, signal_views, dataset_publication_id, security_asset_pairs = resolved
    asset_ids = tuple(item[1] for item in security_asset_pairs)
    definitions = {item.definition_id: item for item in build_factor_library_manifest().definitions}
    context_ids = tuple(
        key for key in selection.ordered_definition_ids if definitions[key].namespace == "context"
    )
    asset_definition_ids = tuple(
        key for key in selection.ordered_definition_ids if key not in set(context_ids)
    )
    if not asset_definition_ids:
        raise ValueError("v023_asset_factor_required: Context cannot be the sole model input")
    request = FactorMaterializationRequest(
        dataset_publication_id=dataset_publication_id,
        asset_ids=asset_ids,
        asset_type=selection.asset_type,
        definition_ids=asset_definition_ids,
        evaluation_start=evaluation_start,
        evaluation_end=evaluation_end,
    )
    service = FactorMaterializationService(
        engine,
        cache_root=cache_root,
    )
    asset_result = service.materialize(request)
    context_result: FactorMaterializationResult | None = None
    context_artifact_id: uuid.UUID | None = None
    result = asset_result
    if context_ids:
        if evaluation_cohort_version_id is None:
            raise ValueError(
                "v023_context_evaluation_cohort_required: Context materialization "
                "requires the Suite Evaluation Cohort"
            )
        bindings = resolve_context_bindings(
            engine,
            dataset_publication_id=dataset_publication_id,
            evaluation_cohort_version_id=evaluation_cohort_version_id,
            definition_ids=context_ids,
            evaluation_start=evaluation_start,
            evaluation_end=evaluation_end,
        )
        context_result = service.materialize(
            FactorMaterializationRequest(
                dataset_publication_id=dataset_publication_id,
                asset_ids=(),
                asset_type="global_context",
                definition_ids=context_ids,
                evaluation_start=evaluation_start,
                evaluation_end=evaluation_end,
                context_bindings=bindings,
            )
        )
        context_publication = publish_factor_materialization_manifest(
            engine, context_result.manifest_path
        )
        context_artifact_id = context_publication.artifact_id
        result = _combine_axis_materializations(
            cache_root=cache_root.parent / "v023_factor_panel_composite",
            selection=selection,
            asset_result=asset_result,
            context_result=context_result,
            asset_ids=asset_ids,
        )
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
                asset_id: security_id for security_id, asset_id in security_asset_pairs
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
        context_result=context_result,
        context_artifact_id=context_artifact_id,
        signal_result=signal_result,
        signal_artifact_id=signal_artifact_id,
    )


def resolve_context_bindings(
    engine: Engine,
    *,
    dataset_publication_id: uuid.UUID,
    evaluation_cohort_version_id: uuid.UUID,
    definition_ids: tuple[str, ...],
    evaluation_start: date,
    evaluation_end: date,
) -> ContextMaterializationBindings:
    definitions = {item.definition_id: item for item in build_factor_library_manifest().definitions}
    field_keys = {
        str(node.params["field_key"])
        for definition_id in definition_ids
        for node in _walk_expression(definitions[definition_id].raw_expression)
        if node.op == "Field" and "field_key" in node.params
    }
    market_keys = sorted(
        key
        for key in field_keys
        if not key.startswith("FRED.") and not key.startswith("eligible_universe.")
    )
    rate_keys = sorted(key for key in field_keys if key.startswith("FRED."))
    with engine.connect() as connection:
        calendar_artifact_id = connection.execute(
            text(
                "SELECT calendar.artifact_id FROM data.dataset_publication publication "
                "JOIN catalog.calendar_version calendar ON calendar.calendar_version_id="
                "publication.calendar_version_id JOIN lineage.artifact artifact ON "
                "artifact.artifact_id=calendar.artifact_id WHERE "
                "publication.dataset_publication_id=:dataset AND artifact.status='published'"
            ),
            {"dataset": dataset_publication_id},
        ).scalar_one_or_none()
        if calendar_artifact_id is None:
            raise ValueError("v023_context_calendar_binding_missing")
        cohort_exists = connection.execute(
            text(
                "SELECT 1 FROM experiment.v022_evaluation_cohort_version cohort "
                "JOIN lineage.artifact artifact ON artifact.artifact_id=cohort.artifact_id "
                "WHERE cohort.evaluation_cohort_version_id=:cohort "
                "AND artifact.status='published'"
            ),
            {"cohort": evaluation_cohort_version_id},
        ).scalar_one_or_none()
        if cohort_exists is None:
            raise ValueError("v023_context_evaluation_cohort_unpublished")
        market_bindings: list[ContextMarketBinding] = []
        for input_key in market_keys:
            symbol, semantic_field = input_key.split(".", 1)
            if semantic_field not in {
                "close_adj",
                "close_raw",
                "volume_provider_split_normalized",
            }:
                raise ValueError(f"v023_context_market_field_unsupported:{input_key}")
            source_field = (
                "volume_raw"
                if semantic_field == "volume_provider_split_normalized"
                else semantic_field
            )
            row = (
                connection.execute(
                    text(
                        f"SELECT bar.dataset_publication_id,bar.asset_id FROM data.daily_bar bar "
                        "JOIN data.dataset_publication publication ON "
                        "publication.dataset_publication_id=bar.dataset_publication_id "
                        "JOIN lineage.artifact artifact ON "
                        "artifact.artifact_id=publication.artifact_id "
                        "JOIN catalog.security security ON security.legacy_asset_id=bar.asset_id "
                        "WHERE EXISTS (SELECT 1 FROM catalog.security_profile profile "
                        "WHERE profile.security_id=security.security_id AND "
                        "upper(profile.symbol) IN (:symbol,:caret_symbol)) "
                        f"AND bar.{source_field} IS NOT NULL "
                        "AND bar.session_date BETWEEN :start AND :end "
                        "AND artifact.status='published' GROUP BY "
                        "bar.dataset_publication_id,bar.asset_id "
                        "ORDER BY (bar.dataset_publication_id=:preferred) DESC,"
                        "count(*) DESC LIMIT 1"
                    ),
                    {
                        "symbol": symbol.upper(),
                        "caret_symbol": f"^{symbol.upper()}",
                        "start": evaluation_start,
                        "end": evaluation_end,
                        "preferred": dataset_publication_id,
                    },
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise ValueError(f"v023_context_market_binding_missing:{input_key}")
            market_bindings.append(
                ContextMarketBinding(
                    input_key=input_key,
                    dataset_publication_id=cast(uuid.UUID, row["dataset_publication_id"]),
                    asset_id=cast(uuid.UUID, row["asset_id"]),
                    source_field=source_field,
                )
            )
        rate_bindings: list[ContextRateBinding] = []
        for input_key in rate_keys:
            series_key = input_key.removeprefix("FRED.")
            row = (
                connection.execute(
                    text(
                        "SELECT observation.dataset_publication_id FROM data.rate_observation "
                        "observation JOIN data.dataset_publication publication ON "
                        "publication.dataset_publication_id=observation.dataset_publication_id "
                        "JOIN lineage.artifact artifact ON "
                        "artifact.artifact_id=publication.artifact_id "
                        "WHERE upper(observation.series_key)=:series AND "
                        "observation.observation_date BETWEEN :start AND :end "
                        "AND artifact.status='published' GROUP BY "
                        "observation.dataset_publication_id "
                        "ORDER BY count(*) DESC LIMIT 1"
                    ),
                    {
                        "series": series_key.upper(),
                        "start": evaluation_start,
                        "end": evaluation_end,
                    },
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise ValueError(f"v023_context_rate_binding_missing:{input_key}")
            rate_bindings.append(
                ContextRateBinding(
                    input_key=input_key,
                    dataset_publication_id=cast(uuid.UUID, row["dataset_publication_id"]),
                    series_key=series_key,
                )
            )
    return ContextMaterializationBindings(
        calendar_artifact_id=cast(uuid.UUID, calendar_artifact_id),
        evaluation_cohort_version_id=evaluation_cohort_version_id,
        market_bindings=tuple(market_bindings),
        rate_bindings=tuple(rate_bindings),
    )


def _combine_axis_materializations(
    *,
    cache_root: Path,
    selection: CompiledFeaturePackSelection,
    asset_result: FactorMaterializationResult,
    context_result: FactorMaterializationResult,
    asset_ids: tuple[uuid.UUID, ...],
) -> FactorMaterializationResult:
    effective_start = max(asset_result.effective_start, context_result.effective_start)
    evaluation_end = min(asset_result.evaluation_end, context_result.evaluation_end)
    definitions = {item.definition_id: item for item in build_factor_library_manifest().definitions}
    asset_manifest = json.loads(asset_result.manifest_path.read_text(encoding="utf-8"))
    context_manifest = json.loads(context_result.manifest_path.read_text(encoding="utf-8"))
    cache_document = {
        "schema_version": "v0.23.factor_materialization.v1",
        "dataset_publication_id": asset_manifest["dataset_publication_id"],
        "asset_ids": tuple(sorted(str(value) for value in asset_ids)),
        "asset_type": selection.asset_type,
        "definition_ids": selection.ordered_definition_ids,
        "expression_fingerprints": tuple(
            definitions[key].expression_fingerprint for key in selection.ordered_definition_ids
        ),
        "evaluation_start": asset_manifest["evaluation_start"],
        "evaluation_end": evaluation_end.isoformat(),
        "reference_market_bindings": (),
        "context_bindings": context_manifest["context_bindings"],
        "component_cache_keys": (asset_result.cache_key, context_result.cache_key),
        "broadcast_adapter": {
            "adapter": "BroadcastContextToAssetPanel",
            "membership": "frozen_graph_asset_panel",
            "cross_session_fill": False,
        },
    }
    cache_key = sha256_hexdigest(cache_document)
    target = cache_root / cache_key[:2] / cache_key
    cached = _verified_composite_manifest(target, cache_key)
    if cached is not None:
        return _composite_result(target, cached, reused=True)
    asset_frame = _load_factor_frame(asset_result)
    context_frame = _load_factor_frame(context_result)
    asset_frame = asset_frame.loc[
        (asset_frame.index.get_level_values("session_date") >= pd.Timestamp(effective_start))
        & (asset_frame.index.get_level_values("session_date") <= pd.Timestamp(evaluation_end))
    ]
    context_frame = context_frame.droplevel("asset_id")
    if context_frame.index.has_duplicates:
        raise ValueError("v023_context_materialization_duplicate_sessions")
    combined = asset_frame.join(context_frame, on="session_date", how="left")
    combined = combined.loc[:, list(selection.ordered_definition_ids)]
    if combined.empty:
        raise ValueError("v023_composite_factor_materialization_empty")
    cache_root.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{cache_key}.", dir=target.parent))
    try:
        partitions: list[dict[str, object]] = []
        years = combined.index.get_level_values("session_date").year
        for year in sorted(set(int(value) for value in years)):
            payload = combined.loc[years == year].reset_index()
            path = temporary / f"year={year}" / "factors.parquet"
            path.parent.mkdir(parents=True, exist_ok=True)
            payload.to_parquet(path, index=False, compression="zstd")
            partitions.append(
                {
                    "year": year,
                    "relative_path": path.relative_to(temporary).as_posix(),
                    "row_count": len(payload),
                    "sha256": _file_sha256(path),
                    "byte_count": path.stat().st_size,
                }
            )
        manifest = {
            **cache_document,
            "cache_key": cache_key,
            "effective_start": effective_start.isoformat(),
            "row_count": len(combined),
            "asset_count": len(set(combined.index.get_level_values("asset_id"))),
            "source_asset_count": len(asset_ids),
            "definition_count": len(selection.ordered_definition_ids),
            "partitions": partitions,
            "evaluation_stats": None,
        }
        (temporary / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
            encoding="utf-8",
        )
        if target.exists():
            cached = _verified_composite_manifest(target, cache_key)
            if cached is None:
                raise ValueError("existing composite Factor cache failed validation")
            shutil.rmtree(temporary)
            return _composite_result(target, cached, reused=True)
        os.replace(temporary, target)
    except BaseException:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise
    return _composite_result(target, manifest, reused=False)


def _load_factor_frame(result: FactorMaterializationResult) -> pd.DataFrame:
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    frames = [
        pd.read_parquet(result.cache_directory / str(item["relative_path"]))
        for item in manifest["partitions"]
    ]
    frame = pd.concat(frames, ignore_index=True)
    frame["asset_id"] = frame["asset_id"].astype(str)
    frame["session_date"] = pd.to_datetime(frame["session_date"])
    if frame.duplicated(["asset_id", "session_date"]).any():
        raise ValueError("Factor component has duplicate asset/session rows")
    return frame.set_index(["asset_id", "session_date"]).sort_index()


def _verified_composite_manifest(target: Path, cache_key: str) -> dict[str, Any] | None:
    path = target / "manifest.json"
    if not path.exists():
        return None
    document = cast(dict[str, Any], json.loads(path.read_text(encoding="utf-8")))
    if document.get("cache_key") != cache_key:
        return None
    for item in document.get("partitions", []):
        payload = target / str(item["relative_path"])
        if not payload.exists() or _file_sha256(payload) != item["sha256"]:
            return None
    return document


def _composite_result(
    target: Path, manifest: dict[str, Any], *, reused: bool
) -> FactorMaterializationResult:
    return FactorMaterializationResult(
        cache_key=str(manifest["cache_key"]),
        cache_directory=target,
        manifest_path=target / "manifest.json",
        effective_start=date.fromisoformat(str(manifest["effective_start"])),
        evaluation_end=date.fromisoformat(str(manifest["evaluation_end"])),
        row_count=int(manifest["row_count"]),
        asset_count=int(manifest["asset_count"]),
        definition_count=int(manifest["definition_count"]),
        partition_count=len(manifest["partitions"]),
        reused=reused,
        evaluation_stats=None,
    )


def _walk_expression(node: Any) -> tuple[Any, ...]:
    return (node, *(child for arg in node.args for child in _walk_expression(arg)))


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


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
        f"bird:v0.23:graph-factor-materialization:{compiled_research_graph_id}:{result.cache_key}",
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
    *,
    product_input_snapshot_id: uuid.UUID | None = None,
) -> (
    tuple[
        CompiledFeaturePackSelection,
        tuple[CompiledSignalView, ...],
        uuid.UUID,
        tuple[tuple[uuid.UUID, uuid.UUID], ...],
    ]
    | None
):
    with engine.connect() as connection:
        if product_input_snapshot_id is None:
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
        else:
            row = (
                connection.execute(
                    text(
                        """
                SELECT graph.normalized_graph,graph_artifact.status AS graph_status,
                       input_artifact.status AS context_status,
                       input.dataset_publication_id,
                       dataset_artifact.status AS dataset_status,
                       array_agg(member.security_id ORDER BY member.ordinal) AS security_ids
                  FROM workspace.compiled_research_graph graph
                  JOIN lineage.artifact graph_artifact
                    ON graph_artifact.artifact_id=graph.artifact_id
                  JOIN product.v022_product_input_snapshot input
                    ON input.product_input_snapshot_id=:product_input
                  JOIN lineage.artifact input_artifact
                    ON input_artifact.artifact_id=input.artifact_id
                  JOIN data.dataset_publication dataset
                    ON dataset.dataset_publication_id=input.dataset_publication_id
                  JOIN lineage.artifact dataset_artifact
                    ON dataset_artifact.artifact_id=dataset.artifact_id
                  JOIN product.v022_product_input_member member
                    ON member.product_input_snapshot_id=input.product_input_snapshot_id
                   AND member.is_selectable
                 WHERE graph.compiled_research_graph_id=:graph
                 GROUP BY graph.normalized_graph,graph_artifact.status,
                          input_artifact.status,input.dataset_publication_id,
                          dataset_artifact.status
                        """
                    ),
                    {
                        "graph": compiled_research_graph_id,
                        "product_input": product_input_snapshot_id,
                    },
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            raise ValueError("v023_graph_execution_context_missing")
        normalized = cast(dict[str, Any], row["normalized_graph"])
        raw_selection = normalized.get("factor_selection")
        if raw_selection is None:
            return None
        if any(
            row[key] != "published" for key in ("graph_status", "context_status", "dataset_status")
        ):
            raise ValueError("v023_graph_materialization_lineage_unpublished")
        selection = CompiledFeaturePackSelection.model_validate(raw_selection)
        signal_views = tuple(
            CompiledSignalView.model_validate(item) for item in normalized.get("signal_views", [])
        )
        security_ids = tuple(
            value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
            for value in row["security_ids"]
        )
        legacy_rows = connection.execute(
            text(
                "SELECT security_id,legacy_asset_id FROM catalog.security "
                "WHERE security_id = ANY(:security_ids)"
            ),
            {"security_ids": list(security_ids)},
        ).mappings()
        legacy_by_security = {item["security_id"]: item["legacy_asset_id"] for item in legacy_rows}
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
