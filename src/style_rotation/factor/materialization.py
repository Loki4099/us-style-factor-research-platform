from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pandas as pd
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.logical_daily_bar import LogicalDailyBarReader
from style_rotation.experiment.diagnostics.contracts import (
    load_processing_diagnostic_policy,
)
from style_rotation.experiment.diagnostics.node_bundle import (
    ProcessingNodeBundleRequest,
    ProcessingNodeBundleResult,
    bundle_coverage,
    load_processing_node_bundle,
    missing_bundle_nodes,
    write_processing_node_bundle,
)
from style_rotation.factor.construction_index import construction_entry, construction_index
from style_rotation.factor.context_input_adapter import (
    ContextInputBatch,
    ContextMarketBinding,
    ContextRateBinding,
    load_context_input_batch,
)
from style_rotation.factor.expression_runtime import EvaluationStats, ExpressionRuntime
from style_rotation.factor.library_catalog import AssetType, build_factor_library_manifest
from style_rotation.factor.market_input_adapter import MarketInputBatch, load_market_input_batch
from style_rotation.factor.reference_input_adapter import (
    ReferenceMarketBinding,
    load_reference_market_inputs,
)


@dataclass(frozen=True, slots=True)
class ContextDatasetActivation:
    dataset_key: str
    purpose: str
    channel_key: str
    activation_id: UUID
    activation_artifact_id: UUID
    dataset_publication_id: UUID
    gate_assessment_id: UUID
    gate_artifact_id: UUID


@dataclass(frozen=True, slots=True)
class ContextMaterializationBindings:
    calendar_artifact_id: UUID
    evaluation_cohort_version_id: UUID
    market_bindings: tuple[ContextMarketBinding, ...]
    rate_bindings: tuple[ContextRateBinding, ...]
    dataset_activations: tuple[ContextDatasetActivation, ...] = ()


@dataclass(frozen=True, slots=True)
class ProbeNodeSelection:
    definition_id: str
    node_fingerprints: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.definition_id.strip() or not self.node_fingerprints:
            raise ValueError("probe selection requires one definition and at least one node")
        if len(set(self.node_fingerprints)) != len(self.node_fingerprints):
            raise ValueError("probe selection node fingerprints must be unique")


@dataclass(frozen=True, slots=True)
class FactorMaterializationRequest:
    dataset_publication_id: UUID
    asset_ids: tuple[UUID, ...]
    asset_type: AssetType
    definition_ids: tuple[str, ...]
    evaluation_start: date
    evaluation_end: date
    reference_market_bindings: tuple[ReferenceMarketBinding, ...] = ()
    context_bindings: ContextMaterializationBindings | None = None
    probe_node_selections: tuple[ProbeNodeSelection, ...] = ()

    def __post_init__(self) -> None:
        if not self.asset_ids and self.asset_type != "global_context":
            raise ValueError("Factor materialization requires at least one asset")
        if len(self.asset_ids) != len(set(self.asset_ids)):
            raise ValueError("Factor materialization asset IDs must be unique")
        if not self.definition_ids:
            raise ValueError("Factor materialization requires at least one definition")
        if len(self.definition_ids) != len(set(self.definition_ids)):
            raise ValueError("Factor materialization definition IDs must be unique")
        if self.evaluation_start > self.evaluation_end:
            raise ValueError("evaluation_start must not follow evaluation_end")
        probe_definitions = [item.definition_id for item in self.probe_node_selections]
        if len(set(probe_definitions)) != len(probe_definitions):
            raise ValueError("probe selections must contain each definition at most once")
        unknown_probe_definitions = set(probe_definitions).difference(self.definition_ids)
        if unknown_probe_definitions:
            raise ValueError("probe selections must belong to materialized definitions")


@dataclass(frozen=True, slots=True)
class FactorMaterializationResult:
    cache_key: str
    cache_directory: Path
    manifest_path: Path
    effective_start: date
    evaluation_end: date
    row_count: int
    asset_count: int
    definition_count: int
    partition_count: int
    reused: bool
    evaluation_stats: EvaluationStats | None
    node_bundles: tuple[ProcessingNodeBundleResult, ...] = ()


InputLoader = Callable[..., MarketInputBatch]
ReferenceInputLoader = Callable[..., dict[str, pd.Series]]
ContextInputLoader = Callable[..., ContextInputBatch]


class FactorMaterializationService:
    """Selected-output, content-addressed v0.23 factor materializer.

    The immutable Dataset Publication is the input revision. Payloads are split by
    calendar year, written atomically, and verified by checksum before reuse.
    """

    def __init__(
        self,
        engine: Engine,
        *,
        cache_root: Path,
        input_loader: InputLoader = load_market_input_batch,
        reference_input_loader: ReferenceInputLoader = load_reference_market_inputs,
        context_input_loader: ContextInputLoader = load_context_input_batch,
        node_bundle_root: Path | None = None,
    ) -> None:
        self._engine = engine
        self._cache_root = cache_root
        self._input_loader = input_loader
        self._reference_input_loader = reference_input_loader
        self._context_input_loader = context_input_loader
        self._node_bundle_root = node_bundle_root

    def materialize(self, request: FactorMaterializationRequest) -> FactorMaterializationResult:
        definitions_by_id = {
            item.definition_id: item for item in build_factor_library_manifest().definitions
        }
        unknown = sorted(set(request.definition_ids) - set(definitions_by_id))
        if unknown:
            raise ValueError(f"unknown factor definitions: {unknown}")
        definitions = tuple(definitions_by_id[key] for key in request.definition_ids)
        construction_entries = {
            definition.definition_id: construction_entry(definition.definition_id)
            for definition in definitions
        }
        probe_nodes = {
            fingerprint: expression
            for selection in request.probe_node_selections
            for fingerprint, expression in construction_entries[selection.definition_id]
            .resolve_nodes(selection.node_fingerprints)
            .items()
        }
        terminal_node_fingerprints = tuple(
            construction_entries[definition.definition_id].graph.stored_terminal_fingerprint
            for definition in definitions
        )
        copied_terminals = set(probe_nodes).intersection(terminal_node_fingerprints)
        if copied_terminals:
            raise ValueError("terminal nodes are read from Factor materialization, not bundles")
        if probe_nodes and self._node_bundle_root is None:
            raise ValueError("probe nodes require a ProcessingNodeBundle cache root")
        context_definitions = tuple(item for item in definitions if item.namespace == "context")
        if context_definitions and len(context_definitions) != len(definitions):
            raise ValueError("Context and asset-axis definitions cannot share one materialization")
        if context_definitions and request.context_bindings is None:
            raise ValueError("Context materialization bindings are required")
        if not context_definitions and request.context_bindings is not None:
            raise ValueError("Context materialization bindings require Context definitions")
        incompatible = tuple(
            item.definition_id
            for item in definitions
            if request.asset_type not in item.applicable_asset_types
        )
        if incompatible:
            raise ValueError(
                f"factor definitions are incompatible with {request.asset_type}: "
                + ", ".join(incompatible)
            )

        cache_document = {
            "schema_version": "v0.23.factor_materialization.v1",
            "dataset_publication_id": str(request.dataset_publication_id),
            "asset_ids": tuple(sorted(str(value) for value in request.asset_ids)),
            "asset_type": request.asset_type,
            "definition_ids": request.definition_ids,
            "expression_fingerprints": tuple(item.expression_fingerprint for item in definitions),
            "evaluation_start": request.evaluation_start.isoformat(),
            "evaluation_end": request.evaluation_end.isoformat(),
            "reference_market_bindings": tuple(
                {
                    "input_key": item.input_key,
                    "dataset_publication_id": str(item.dataset_publication_id),
                    "asset_id": str(item.asset_id),
                    "source_field": item.source_field,
                }
                for item in request.reference_market_bindings
            ),
            "context_bindings": _context_binding_document(request.context_bindings),
        }
        cache_key = sha256_hexdigest(cache_document)
        target = self._cache_root / cache_key[:2] / cache_key
        cached = _read_verified_manifest(target, cache_key)
        if cached is not None and not probe_nodes:
            return _result_from_manifest(target, cached, reused=True, stats=None)

        bundle_request = None
        existing_bundles: tuple[ProcessingNodeBundleResult, ...] = ()
        missing_probe_nodes = tuple(probe_nodes)
        if probe_nodes:
            assert self._node_bundle_root is not None
            bundle_request = ProcessingNodeBundleRequest(
                construction_snapshot_fingerprint=(self._published_construction_fingerprint()),
                base_factor_materialization_fingerprint=cache_key,
                dataset_publication_id=request.dataset_publication_id,
                asset_set_fingerprint=sha256_hexdigest(
                    tuple(sorted(str(value) for value in request.asset_ids))
                ),
                calculation_context_fingerprint=sha256_hexdigest(cache_document),
                evaluation_start=request.evaluation_start,
                evaluation_end=request.evaluation_end,
                node_fingerprints=tuple(probe_nodes),
                terminal_node_fingerprints=terminal_node_fingerprints,
            )
            coverage = bundle_coverage(
                root=self._node_bundle_root,
                context_fingerprint=bundle_request.context_fingerprint,
            )
            missing_probe_nodes = missing_bundle_nodes(
                root=self._node_bundle_root,
                context_fingerprint=bundle_request.context_fingerprint,
                requested_nodes=tuple(probe_nodes),
            )
            manifests = tuple(
                dict.fromkeys(
                    manifest for node in probe_nodes for manifest in coverage.get(node, ())
                )
            )
            existing_bundles = tuple(load_processing_node_bundle(path) for path in manifests)
            if cached is not None and not missing_probe_nodes:
                return _result_from_manifest(
                    target,
                    cached,
                    reused=True,
                    stats=None,
                    node_bundles=existing_bundles,
                )

        required_history = max(item.history.required_history_sessions for item in definitions)
        if request.context_bindings is not None:
            input_start = self._calendar_input_start(
                request.context_bindings.calendar_artifact_id,
                request.evaluation_start,
                required_history,
            )
            context_batch = self._context_input_loader(
                self._engine,
                calendar_artifact_id=request.context_bindings.calendar_artifact_id,
                market_bindings=request.context_bindings.market_bindings,
                rate_bindings=request.context_bindings.rate_bindings,
                eligible_dataset_publication_id=request.dataset_publication_id,
                evaluation_cohort_version_id=(
                    request.context_bindings.evaluation_cohort_version_id
                ),
                coverage_start=input_start.isoformat(),
                coverage_end=request.evaluation_end.isoformat(),
            )
            runtime_inputs = context_batch.inputs
            materialized_asset_count = 1
            source_asset_count = context_batch.eligible_asset_count
            session_source = next(iter(context_batch.inputs.values()))
        else:
            input_start = self._input_start(
                request.dataset_publication_id,
                request.asset_ids,
                request.evaluation_start,
                required_history,
            )
            batch = self._input_loader(
                self._engine,
                dataset_publication_id=request.dataset_publication_id,
                asset_ids=request.asset_ids,
                coverage_start=input_start.isoformat(),
                coverage_end=request.evaluation_end.isoformat(),
            )
            reference_inputs = self._reference_input_loader(
                self._engine,
                bindings=request.reference_market_bindings,
                coverage_start=input_start.isoformat(),
                coverage_end=request.evaluation_end.isoformat(),
            )
            runtime_inputs = {**batch.inputs, **reference_inputs}
            materialized_asset_count = batch.asset_count
            source_asset_count = batch.asset_count
            session_source = batch.inputs["close_adj"]
        sessions = tuple(
            pd.Timestamp(value).date()
            for value in session_source.index.get_level_values("session_date")
            .unique()
            .sort_values()
        )
        effective_start = _common_effective_start(
            sessions,
            request.evaluation_start,
            required_history,
        )
        evaluated = ExpressionRuntime(runtime_inputs).evaluate_definitions(
            () if cached is not None else definitions,
            selected_probe_nodes={node: probe_nodes[node] for node in missing_probe_nodes},
        )
        node_bundles = existing_bundles
        if missing_probe_nodes:
            assert self._node_bundle_root is not None
            assert bundle_request is not None
            missing_request = bundle_request.model_copy(
                update={"node_fingerprints": missing_probe_nodes}
            )
            node_bundle = write_processing_node_bundle(
                root=self._node_bundle_root,
                request=missing_request,
                outputs=evaluated.probe_outputs,
                policy=load_processing_diagnostic_policy().bundle_policy,
            )
            node_bundles = (*existing_bundles, node_bundle)
        if cached is not None:
            return _result_from_manifest(
                target,
                cached,
                reused=True,
                stats=evaluated.stats,
                node_bundles=node_bundles,
            )
        frame = pd.DataFrame(evaluated.outputs)
        session_index = frame.index.get_level_values("session_date")
        frame = frame.loc[
            (session_index >= pd.Timestamp(effective_start))
            & (session_index <= pd.Timestamp(request.evaluation_end))
        ]
        if frame.empty:
            raise ValueError("Factor materialization produced no evaluation rows")

        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=f".{cache_key}.", dir=target.parent))
        try:
            partitions: list[dict[str, object]] = []
            years = frame.index.get_level_values("session_date").year
            for year in sorted(set(int(value) for value in years)):
                payload = frame.loc[years == year].reset_index()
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
            manifest: dict[str, Any] = {
                **cache_document,
                "cache_key": cache_key,
                "effective_start": effective_start.isoformat(),
                "row_count": len(frame),
                "asset_count": materialized_asset_count,
                "source_asset_count": source_asset_count,
                "definition_count": len(definitions),
                "partitions": partitions,
                "evaluation_stats": {
                    "unique_nodes": evaluated.stats.unique_nodes,
                    "cache_hits": evaluated.stats.cache_hits,
                    "requested_outputs": evaluated.stats.requested_outputs,
                    "requested_probe_outputs": evaluated.stats.requested_probe_outputs,
                },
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
                if cached is not None:
                    shutil.rmtree(temporary)
                    return _result_from_manifest(target, cached, reused=True, stats=None)
                raise ValueError("existing Factor cache entry failed checksum validation")
            os.replace(temporary, target)
        except BaseException:
            if temporary.exists():
                shutil.rmtree(temporary)
            raise
        return _result_from_manifest(
            target,
            manifest,
            reused=False,
            stats=evaluated.stats,
            node_bundles=node_bundles,
        )

    def _input_start(
        self,
        dataset_publication_id: UUID,
        asset_ids: tuple[UUID, ...],
        evaluation_start: date,
        required_history: int,
    ) -> date:
        return LogicalDailyBarReader(self._engine).history_start(
            dataset_publication_id=dataset_publication_id,
            asset_ids=asset_ids,
            evaluation_start=evaluation_start,
            required_history=required_history,
        )

    def _calendar_input_start(
        self, calendar_artifact_id: UUID, evaluation_start: date, required_history: int
    ) -> date:
        with self._engine.connect() as connection:
            value = connection.scalar(
                text(
                    "SELECT min(session_date) FROM ("
                    "SELECT session.session_date FROM catalog.calendar_session session "
                    "JOIN catalog.calendar_version version ON "
                    "version.calendar_version_id=session.calendar_version_id "
                    "WHERE version.artifact_id=:artifact AND "
                    "session.session_date<=:evaluation_start "
                    "ORDER BY session.session_date DESC LIMIT :session_count) history"
                ),
                {
                    "artifact": calendar_artifact_id,
                    "evaluation_start": evaluation_start,
                    "session_count": required_history + 1,
                },
            )
        if not isinstance(value, date):
            raise ValueError("Calendar has no sessions at or before evaluation_start")
        return value

    def _published_construction_fingerprint(self) -> str:
        try:
            with self._engine.connect() as connection:
                value = connection.scalar(
                    text(
                        "SELECT construction_index_fingerprint FROM "
                        "factor.v023_construction_snapshot ORDER BY created_at DESC LIMIT 1"
                    )
                )
        except SQLAlchemyError:
            value = None
        if isinstance(value, str):
            return value
        # Isolated runtime tests have no v0.23 publication schema. Production
        # must use the immutable snapshot row above.
        return construction_index().index_fingerprint


def _context_binding_document(
    bindings: ContextMaterializationBindings | None,
) -> dict[str, object] | None:
    if bindings is None:
        return None
    return {
        "calendar_artifact_id": str(bindings.calendar_artifact_id),
        "evaluation_cohort_version_id": str(bindings.evaluation_cohort_version_id),
        "dataset_activations": tuple(
            {
                "dataset_key": item.dataset_key,
                "purpose": item.purpose,
                "channel_key": item.channel_key,
                "activation_id": str(item.activation_id),
                "activation_artifact_id": str(item.activation_artifact_id),
                "dataset_publication_id": str(item.dataset_publication_id),
                "gate_assessment_id": str(item.gate_assessment_id),
                "gate_artifact_id": str(item.gate_artifact_id),
            }
            for item in bindings.dataset_activations
        ),
        "market_bindings": tuple(
            {
                "input_key": item.input_key,
                "dataset_publication_id": str(item.dataset_publication_id),
                "asset_id": str(item.asset_id),
                "source_field": item.source_field,
            }
            for item in bindings.market_bindings
        ),
        "rate_bindings": tuple(
            {
                "input_key": item.input_key,
                "dataset_publication_id": str(item.dataset_publication_id),
                "series_key": item.series_key,
            }
            for item in bindings.rate_bindings
        ),
    }


def _common_effective_start(
    sessions: tuple[date, ...], requested_start: date, required_history: int
) -> date:
    eligible = tuple(value for value in sessions if value >= requested_start)
    if not eligible:
        raise ValueError("Dataset has no session on or after evaluation_start")
    prior_count = sum(value < eligible[0] for value in sessions)
    missing = max(0, required_history - prior_count)
    if missing >= len(eligible):
        raise ValueError("Dataset does not contain enough common warm-up history")
    return eligible[missing]


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_verified_manifest(target: Path, cache_key: str) -> dict[str, Any] | None:
    path = target / "manifest.json"
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if document.get("cache_key") != cache_key:
            return None
        for partition in document["partitions"]:
            payload = target / partition["relative_path"]
            if not payload.is_file() or _file_sha256(payload) != partition["sha256"]:
                return None
        return cast(dict[str, Any], document)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def load_verified_factor_materialization(
    *, cache_root: Path, cache_key: str
) -> FactorMaterializationResult:
    """Resolve one byte-verified, content-addressed Factor materialization."""

    target = cache_root / cache_key[:2] / cache_key
    manifest = _read_verified_manifest(target, cache_key)
    if manifest is None:
        raise ValueError("Factor materialization cache is absent or failed verification")
    result = _result_from_manifest(target, manifest, reused=True, stats=None)
    if result.definition_count < 1 or result.asset_count < 1 or result.row_count < 1:
        raise ValueError("Factor materialization cache has an invalid nonempty contract")
    return result


def load_factor_materialization_columns(
    result: FactorMaterializationResult,
    *,
    columns: tuple[str, ...],
) -> dict[str, pd.Series]:
    """Read selected columns from a checksum-verified Factor materialization."""

    if not columns or len(set(columns)) != len(columns):
        raise ValueError("Factor materialization column request is invalid")
    manifest = _read_verified_manifest(result.cache_directory, result.cache_key)
    if manifest is None:
        raise ValueError("Factor materialization failed checksum verification")
    frames: list[pd.DataFrame] = []
    for partition in manifest["partitions"]:
        path = result.cache_directory / partition["relative_path"]
        frame = pd.read_parquet(path, columns=["asset_id", "session_date", *columns])
        frames.append(frame)
    if not frames:
        raise ValueError("Factor materialization contains no partitions")
    combined = pd.concat(frames, ignore_index=True)
    combined["asset_id"] = combined["asset_id"].astype(str)
    combined["session_date"] = pd.to_datetime(combined["session_date"])
    combined = combined.set_index(["asset_id", "session_date"]).sort_index()
    return {
        column: pd.to_numeric(combined[column], errors="coerce").astype("float64")
        for column in columns
    }


def _result_from_manifest(
    target: Path,
    manifest: dict[str, Any],
    *,
    reused: bool,
    stats: EvaluationStats | None,
    node_bundles: tuple[ProcessingNodeBundleResult, ...] = (),
) -> FactorMaterializationResult:
    return FactorMaterializationResult(
        cache_key=manifest["cache_key"],
        cache_directory=target,
        manifest_path=target / "manifest.json",
        effective_start=date.fromisoformat(manifest["effective_start"]),
        evaluation_end=date.fromisoformat(manifest["evaluation_end"]),
        row_count=int(manifest["row_count"]),
        asset_count=int(manifest["asset_count"]),
        definition_count=int(manifest["definition_count"]),
        partition_count=len(manifest["partitions"]),
        reused=reused,
        evaluation_stats=stats,
        node_bundles=node_bundles,
    )
