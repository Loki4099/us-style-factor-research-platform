from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import cast

import pandas as pd
from sqlalchemy import Engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.lineage.service import ArtifactService, DependencyInput
from style_rotation.v023.factor_materialization import FactorMaterializationResult
from style_rotation.v023.factor_payload_adapter import (
    evaluate_ordered_signal_views,
    load_ordered_factor_panel,
)
from style_rotation.v023.signal_views import CompiledSignalView


@dataclass(frozen=True, slots=True)
class SignalViewMaterializationResult:
    cache_key: str
    cache_directory: Path
    manifest_path: Path
    row_count: int
    signal_count: int
    partition_count: int
    requested_start: date
    effective_start: date
    evaluation_end: date
    reused: bool


class SignalViewMaterializationService:
    def __init__(self, *, cache_root: Path) -> None:
        self._cache_root = cache_root

    def materialize(
        self,
        factor_materialization: FactorMaterializationResult,
        *,
        ordered_definition_ids: tuple[str, ...],
        signal_views: tuple[CompiledSignalView, ...],
        security_id_by_asset_id: Mapping[uuid.UUID, uuid.UUID],
    ) -> SignalViewMaterializationResult:
        if not signal_views:
            raise ValueError("Signal materialization requires at least one Signal View")
        signal_ids = tuple(item.signal_view_id for item in signal_views)
        if len(signal_ids) != len(set(signal_ids)):
            raise ValueError("Signal materialization requires unique Signal Views")
        if not security_id_by_asset_id or len(set(security_id_by_asset_id.values())) != len(
            security_id_by_asset_id
        ):
            raise ValueError("Signal materialization requires a one-to-one Security projection")
        factor_manifest = json.loads(
            factor_materialization.manifest_path.read_text(encoding="utf-8")
        )
        requested_start = date.fromisoformat(str(factor_manifest["evaluation_start"]))
        cache_document = {
            # v3 makes the content identity explicitly Graph-independent.  The
            # same immutable daily Signal panel can therefore be bound to the
            # weekly and monthly Graphs without publishing conflicting lineage.
            # The cache generation is distinct from the short-lived v2 draft,
            # which still carried an artifact-v1 binding in development stores.
            "schema_version": "v0.23.signal_view_materialization.v3",
            "factor_materialization_cache_key": factor_materialization.cache_key,
            "ordered_definition_ids": ordered_definition_ids,
            "signal_view_ids": signal_ids,
            "signal_fingerprints": tuple(
                item.signal_fingerprint for item in signal_views
            ),
            "effective_start": factor_materialization.effective_start.isoformat(),
            "requested_start": requested_start.isoformat(),
            "evaluation_end": factor_materialization.evaluation_end.isoformat(),
            "security_id_by_asset_id": tuple(
                (str(asset_id), str(security_id))
                for asset_id, security_id in security_id_by_asset_id.items()
            ),
        }
        cache_key = sha256_hexdigest(cache_document)
        target = self._cache_root / cache_key[:2] / cache_key
        cached = _read_verified_manifest(target, cache_key)
        if cached is not None:
            return _result(target, cached, reused=True)

        factors = load_ordered_factor_panel(
            factor_materialization,
            ordered_definition_ids=ordered_definition_ids,
        )
        signals = evaluate_ordered_signal_views(factors, signal_views=signal_views)
        if signals.empty:
            raise ValueError("Signal View materialization produced no rows")
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=f".{cache_key}.", dir=target.parent))
        try:
            partitions: list[dict[str, object]] = []
            years = signals.index.get_level_values("session_date").year
            for year in sorted(set(int(value) for value in years)):
                payload = signals.loc[years == year].reset_index()
                projected = payload["asset_id"].map(
                    {
                        str(asset_id): str(security_id)
                        for asset_id, security_id in security_id_by_asset_id.items()
                    }
                )
                if projected.isna().any():
                    raise ValueError("Signal payload contains an unprojected Asset identity")
                payload["asset_id"] = projected
                path = temporary / f"year={year}" / "signals.parquet"
                path.parent.mkdir(parents=True, exist_ok=True)
                payload.to_parquet(path, index=False, compression="zstd")
                partitions.append(
                    {
                        "year": year,
                        "relative_path": path.relative_to(temporary).as_posix(),
                        "row_count": len(payload),
                        "byte_count": path.stat().st_size,
                        "sha256": _file_sha256(path),
                    }
                )
            manifest = {
                **cache_document,
                "cache_key": cache_key,
                "row_count": len(signals),
                "signal_count": len(signal_views),
                "partitions": partitions,
            }
            (temporary / "manifest.json").write_text(
                json.dumps(
                    manifest,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n",
                encoding="utf-8",
            )
            if target.exists():
                cached = _read_verified_manifest(target, cache_key)
                if cached is None:
                    raise ValueError("existing Signal View cache failed validation")
                shutil.rmtree(temporary)
                return _result(target, cached, reused=True)
            os.replace(temporary, target)
        except BaseException:
            if temporary.exists():
                shutil.rmtree(temporary)
            raise
        return _result(target, manifest, reused=False)


def publish_graph_signal_materialization(
    engine: Engine,
    *,
    compiled_research_graph_id: uuid.UUID,
    factor_materialization_artifact_id: uuid.UUID,
    result: SignalViewMaterializationResult,
) -> uuid.UUID:
    with engine.connect() as connection:
        graph_exists = connection.execute(
            text(
                "SELECT 1 FROM workspace.compiled_research_graph graph "
                "JOIN lineage.artifact artifact ON artifact.artifact_id=graph.artifact_id "
                "WHERE graph.compiled_research_graph_id=:graph "
                "AND artifact.status='published'"
            ),
            {"graph": compiled_research_graph_id},
        ).scalar_one_or_none()
        views = tuple(
            connection.execute(
                text(
                    "SELECT dependency.depends_on_artifact_id "
                    "FROM workspace.compiled_research_graph graph "
                    "JOIN lineage.artifact_dependency dependency "
                    "ON dependency.artifact_id=graph.artifact_id "
                    "WHERE graph.compiled_research_graph_id=:graph "
                    "AND dependency.role='v023_signal_view' "
                    "ORDER BY dependency.ordinal"
                ),
                {"graph": compiled_research_graph_id},
            ).scalars()
        )
    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    if graph_exists is None:
        raise ValueError("Signal materialization requires a published compiled Graph")
    if len(views) != result.signal_count:
        raise ValueError("Signal materialization lineage does not match the compiled Graph")
    dependencies = _signal_materialization_dependencies(
        factor_materialization_artifact_id=factor_materialization_artifact_id,
        signal_view_artifact_ids=views,
    )
    publication = ArtifactService(engine).publish(
        artifact_type="v023_signal_view_materialization",
        artifact_key=result.cache_key,
        version_number=2,
        semantic_payload=manifest,
        content_payload=manifest,
        dependencies=dependencies,
        reason="publish verified v0.23 Signal View materialization",
        deterministic_artifact_id=True,
    )
    with engine.begin() as connection:
        connection.execute(
            text(
                """
            INSERT INTO workspace.v023_graph_signal_materialization_binding (
              graph_signal_materialization_binding_id,compiled_research_graph_id,
              signal_materialization_artifact_id,factor_materialization_artifact_id,
              cache_key,requested_start,effective_start,evaluation_end,signal_count
            ) VALUES (:id,:graph,:signal,:factor,:cache,:requested,:start,:end,:count)
            ON CONFLICT (compiled_research_graph_id,cache_key) DO NOTHING
            """
            ),
            {
                "id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"bird:v0.23:graph-signal-materialization:{compiled_research_graph_id}:"
                    f"{result.cache_key}",
                ),
                "graph": compiled_research_graph_id,
                "signal": publication.artifact_id,
                "factor": factor_materialization_artifact_id,
                "cache": result.cache_key,
                "start": result.effective_start,
                "requested": result.requested_start,
                "end": result.evaluation_end,
                "count": result.signal_count,
            },
        )
        bound = connection.execute(
            text(
                """
            SELECT signal_materialization_artifact_id,
                   factor_materialization_artifact_id,requested_start,
                   effective_start,evaluation_end,signal_count
              FROM workspace.v023_graph_signal_materialization_binding
             WHERE compiled_research_graph_id=:graph AND cache_key=:cache
            """
            ),
            {"graph": compiled_research_graph_id, "cache": result.cache_key},
        ).mappings().one()
        if dict(bound) != {
            "signal_materialization_artifact_id": publication.artifact_id,
            "factor_materialization_artifact_id": factor_materialization_artifact_id,
            "effective_start": result.effective_start,
            "evaluation_end": result.evaluation_end,
            "signal_count": result.signal_count,
            "requested_start": result.requested_start,
        }:
            raise ValueError("Graph Signal materialization binding identity collision")
    return publication.artifact_id


def _signal_materialization_dependencies(
    *,
    factor_materialization_artifact_id: uuid.UUID,
    signal_view_artifact_ids: tuple[uuid.UUID, ...],
) -> tuple[DependencyInput, ...]:
    """Return content lineage only; Graph ownership belongs to the binding row."""

    return (
        DependencyInput(
            factor_materialization_artifact_id,
            "factor_materialization",
            0,
        ),
        *(
            DependencyInput(artifact_id, "compiled_signal_view", ordinal)
            for ordinal, artifact_id in enumerate(signal_view_artifact_ids)
        ),
    )


def load_verified_signal_panel(*, cache_root: Path, cache_key: str) -> pd.DataFrame:
    """Load one byte-verified Signal materialization in its frozen column order."""

    target = cache_root / cache_key[:2] / cache_key
    manifest = _read_verified_manifest(target, cache_key)
    if manifest is None:
        raise ValueError("Signal View cache is absent or failed byte verification")
    signal_ids = manifest.get("signal_view_ids")
    partitions = manifest.get("partitions")
    if (
        not isinstance(signal_ids, list)
        or not signal_ids
        or len(signal_ids) != len(set(signal_ids))
        or not all(isinstance(item, str) and item for item in signal_ids)
        or not isinstance(partitions, list)
        or not partitions
    ):
        raise ValueError("Signal View Manifest schema is malformed")
    expected_columns = ("session_date", "asset_id", *signal_ids)
    frames: list[pd.DataFrame] = []
    for partition in partitions:
        if not isinstance(partition, dict) or not isinstance(
            partition.get("relative_path"), str
        ):
            raise ValueError("Signal View partition identity is malformed")
        frame = pd.read_parquet(target / partition["relative_path"])
        if tuple(frame.columns) != expected_columns:
            raise ValueError("Signal View payload columns differ from its Manifest")
        if len(frame) != partition.get("row_count"):
            raise ValueError("Signal View partition row count differs from its Manifest")
        frames.append(frame)
    panel = pd.concat(frames, ignore_index=True)
    if len(panel) != manifest.get("row_count"):
        raise ValueError("Signal View row count differs from its Manifest")
    panel["session_date"] = pd.to_datetime(panel["session_date"])
    panel["asset_id"] = panel["asset_id"].astype(str)
    if panel.duplicated(["session_date", "asset_id"]).any():
        raise ValueError("Signal View payload contains duplicate Asset/session rows")
    for signal_id in signal_ids:
        panel[signal_id] = pd.to_numeric(panel[signal_id], errors="coerce").astype(
            "float64"
        )
    return panel.sort_values(["session_date", "asset_id"], kind="stable").reset_index(
        drop=True
    )


def _read_verified_manifest(target: Path, cache_key: str) -> dict[str, object] | None:
    path = target / "manifest.json"
    if not path.exists():
        return None
    try:
        manifest = cast(
            dict[str, object],
            json.loads(path.read_text(encoding="utf-8")),
        )
        if manifest.get("cache_key") != cache_key:
            return None
        partitions = cast(list[dict[str, object]], manifest["partitions"])
        for item in partitions:
            relative_path = cast(str, item["relative_path"])
            byte_count = cast(int, item["byte_count"])
            expected_hash = cast(str, item["sha256"])
            payload = target / relative_path
            if (
                not payload.exists()
                or payload.stat().st_size != byte_count
                or _file_sha256(payload) != expected_hash
            ):
                return None
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    return manifest


def _result(
    target: Path, manifest: dict[str, object], *, reused: bool
) -> SignalViewMaterializationResult:
    partitions = manifest["partitions"]
    if not isinstance(partitions, list):
        raise ValueError("Signal View Manifest partitions are malformed")
    return SignalViewMaterializationResult(
        cache_key=str(manifest["cache_key"]),
        cache_directory=target,
        manifest_path=target / "manifest.json",
        row_count=cast(int, manifest["row_count"]),
        signal_count=cast(int, manifest["signal_count"]),
        partition_count=len(partitions),
        requested_start=date.fromisoformat(cast(str, manifest["requested_start"])),
        effective_start=date.fromisoformat(cast(str, manifest["effective_start"])),
        evaluation_end=date.fromisoformat(cast(str, manifest["evaluation_end"])),
        reused=reused,
    )


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
