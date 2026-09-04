"""The sole MigratoryBird v0.24 Factor materialization path."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Protocol, cast

import numpy as np
import pandas as pd
from sqlalchemy import Engine

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.baseline import RevisionInput, V024BaselineRepository
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.experiment.run_context import ResolvedRunContext, ResolvedRunInputs
from style_rotation.factor.expression_runtime import EvaluationStats, ExpressionRuntime
from style_rotation.factor.input import (
    FactorRuntimeInputs,
    build_factor_runtime_inputs,
    definition_current_input_validity,
    maximum_definition_availability,
)
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.library_contracts import FactorDefinition, TradableAssetType
from style_rotation.factor.revision import (
    FactorDatasetKey,
    FactorDatasetRevisionManifest,
    FactorDefinitionRevisionBinding,
    FactorRevisionPartition,
    load_factor_manifest,
    publish_factor_partitions,
    resolve_factor_revision,
    write_factor_manifest,
)

_DATA_CONTRACT_PATH = (
    Path(__file__).resolve().parents[3] / "v0.24/catalogs/data_contracts.v0.24.0.json"
)


class FactorMaterializationError(ValueError):
    """Factor computation cannot satisfy the frozen v0.24 contract."""


class _DatasetRevisionPublisher(Protocol):
    def publish_dataset_revision(
        self,
        manifest: object,
        *,
        knowledge_cutoff_at: object,
        inputs: tuple[RevisionInput, ...],
    ) -> uuid.UUID: ...


@dataclass(frozen=True, slots=True)
class FactorMaterializationRequest:
    definition_ids: tuple[str, ...]
    materialization_start: date | None = None
    materialization_end: date | None = None

    def __post_init__(self) -> None:
        if not self.definition_ids:
            raise FactorMaterializationError("factor_materialization_requires_definitions")
        if len(self.definition_ids) != len(set(self.definition_ids)):
            raise FactorMaterializationError("factor_materialization_definitions_are_duplicated")
        if (
            self.materialization_start is not None
            and self.materialization_end is not None
            and self.materialization_start > self.materialization_end
        ):
            raise FactorMaterializationError("factor_materialization_window_is_reversed")


@dataclass(frozen=True, slots=True)
class PublishedFactorDataset:
    dataset_key: FactorDatasetKey
    dataset_revision_id: uuid.UUID
    revision_fingerprint: str
    manifest_path: Path
    row_count: int
    partition_count: int
    reused_partition_count: int


@dataclass(frozen=True, slots=True)
class FactorMaterializationResult:
    materialization_id: str
    factor_registry_fingerprint: str
    definition_ids: tuple[str, ...]
    materialization_start: date
    materialization_end: date
    maximum_relative_history_requirement: int
    datasets: tuple[PublishedFactorDataset, ...]
    context: ResolvedRunContext
    reused: bool
    evaluation_stats: EvaluationStats | None

    @property
    def dataset_revision_ids(self) -> tuple[uuid.UUID, ...]:
        return tuple(sorted((item.dataset_revision_id for item in self.datasets), key=str))

    def dataset(self, key: FactorDatasetKey) -> PublishedFactorDataset:
        matches = tuple(item for item in self.datasets if item.dataset_key == key)
        if len(matches) != 1:
            raise LookupError(f"Factor materialization does not contain exactly one {key}")
        return matches[0]


class FactorMaterializationService:
    """Compute or reuse one immutable, frequency-neutral Factor revision."""

    def __init__(
        self,
        repository: _DatasetRevisionPublisher,
        *,
        factor_root: Path,
        maximum_securities_per_bucket: int = 32,
    ) -> None:
        if maximum_securities_per_bucket < 1:
            raise ValueError("Factor Security bucket size must be positive")
        self._repository = repository
        self._factor_root = factor_root.resolve()
        self._maximum_securities_per_bucket = maximum_securities_per_bucket

    @classmethod
    def from_engine(
        cls,
        engine: Engine,
        *,
        factor_root: Path,
        maximum_securities_per_bucket: int = 32,
    ) -> FactorMaterializationService:
        """Use the one v0.24 PostgreSQL Dataset-revision publication lane."""

        repository = cast(_DatasetRevisionPublisher, V024BaselineRepository(engine))
        return cls(
            repository,
            factor_root=factor_root,
            maximum_securities_per_bucket=maximum_securities_per_bucket,
        )

    def materialize(
        self,
        inputs: ResolvedRunInputs,
        request: FactorMaterializationRequest,
    ) -> FactorMaterializationResult:
        context = inputs.context
        start = request.materialization_start or context.window.first_factor_ready_session
        end = request.materialization_end or context.window.result_end_session
        if not (
            context.window.input_history_start <= start <= end <= context.window.result_end_session
        ):
            raise FactorMaterializationError("factor_materialization_window_escaped_run_context")
        registry = load_factor_registry()
        by_id = {item.definition_id: item for item in registry.definitions}
        unknown = sorted(set(request.definition_ids) - set(by_id))
        if unknown:
            raise FactorMaterializationError(f"factor_definitions_are_unknown:{unknown}")
        definition_ids = tuple(sorted(request.definition_ids))
        definitions = tuple(by_id[key] for key in definition_ids)
        maximum_history = max(item.history.required_history_sessions for item in definitions)
        materialization_document = {
            "schema": "migratory_bird.factor_materialization.v0.24",
            "usage_profile": context.profile,
            "factor_registry_fingerprint": registry.fingerprint,
            "selected_definition_ids_and_expression_fingerprints": tuple(
                (item.definition_id, item.expression_fingerprint) for item in definitions
            ),
            "asset_pool_revision_id": context.asset_pool_revision_id,
            "data_binding_set_id": context.data_binding_set_id,
            "quality_gate_id": context.quality_gate_id,
            "input_dataset_revision_ids": tuple(
                sorted({item.dataset_revision_id for item in context.dataset_bindings}, key=str)
            ),
            "materialization_session_range": (start, end),
            "maximum_relative_history_requirement": maximum_history,
        }
        materialization_id = sha256_hexdigest(materialization_document)
        expected_keys = _dataset_keys(definitions)
        cached = self._load_exact(
            materialization_id=materialization_id,
            expected_keys=expected_keys,
            materialization_document=materialization_document,
        )
        if cached is not None:
            return self._publish_result(
                context=context,
                materialization_id=materialization_id,
                definition_ids=definition_ids,
                start=start,
                end=end,
                maximum_history=maximum_history,
                manifests=cached,
                reused=True,
                evaluation_stats=None,
            )

        parents = {
            key: self._find_parent(
                key=key,
                materialization_document=materialization_document,
                start=start,
                end=end,
            )
            for key in expected_keys
        }
        recompute_year = min(
            (parent.coverage_end.year for parent in parents.values() if parent is not None),
            default=start.year,
        )
        output_start = max(start, date(recompute_year, 1, 1))
        outputs: dict[str, pd.Series] = {}
        runtime_by_definition: dict[str, FactorRuntimeInputs] = {}
        evaluation_stats: list[EvaluationStats] = []
        for applicable_asset_types, runtime_definitions in _definition_runtime_groups(definitions):
            runtime = build_factor_runtime_inputs(
                inputs,
                registry=registry,
                definitions=runtime_definitions,
                applicable_asset_types=applicable_asset_types,
            )
            evaluated = ExpressionRuntime(runtime.values).evaluate_definitions(runtime_definitions)
            outputs.update(evaluated.outputs)
            runtime_by_definition.update(
                {item.definition_id: runtime for item in runtime_definitions}
            )
            evaluation_stats.append(evaluated.stats)
        frames = _output_frames(
            outputs,
            runtime_by_definition=runtime_by_definition,
            definitions=definitions,
            context=context,
            output_start=output_start,
            materialization_end=end,
        )
        data_catalog = DataContractsCatalog.model_validate_json(
            _DATA_CONTRACT_PATH.read_text(encoding="utf-8")
        )
        dataset_contracts = {item.key: item for item in data_catalog.datasets}
        source_fingerprints = tuple(
            sorted({item.revision_fingerprint for item in context.dataset_bindings})
        )
        manifests: list[FactorDatasetRevisionManifest] = []
        for key in expected_keys:
            parent = parents[key]
            reused_partitions = _reusable_partitions(parent, before_year=recompute_year)
            partitions = publish_factor_partitions(
                object_root=self._factor_root / "objects",
                dataset_key=key,
                frame=frames[key],
                source_fingerprints=source_fingerprints,
                maximum_securities_per_bucket=self._maximum_securities_per_bucket,
                reused_partitions=reused_partitions,
            )
            contract = dataset_contracts[key]
            manifest = FactorDatasetRevisionManifest(
                dataset_key=key,
                domain=key,
                subject_identity=(
                    "security_sid" if key == "factor_value_daily" else "factor_definition_id"
                ),
                generation_fingerprint=materialization_id,
                parent_revision_fingerprint=(
                    parent.revision_fingerprint if parent is not None else None
                ),
                schema_fingerprint=sha256_hexdigest(contract.model_dump(mode="json")),
                cleaning_version_fingerprint=sha256_hexdigest(
                    registry.materialization_contract.model_dump(mode="json")
                ),
                factor_registry_fingerprint=registry.fingerprint,
                usage_profile=context.profile,
                asset_pool_revision_id=str(context.asset_pool_revision_id),
                data_binding_set_id=str(context.data_binding_set_id),
                quality_gate_id=str(context.quality_gate_id),
                input_dataset_revision_ids=tuple(
                    sorted(
                        {str(item.dataset_revision_id) for item in context.dataset_bindings}
                    )
                ),
                definition_bindings=tuple(
                    FactorDefinitionRevisionBinding(
                        definition_id=item.definition_id,
                        expression_fingerprint=item.expression_fingerprint,
                        required_history_sessions=item.history.required_history_sessions,
                    )
                    for item in definitions
                ),
                materialization_start=start,
                materialization_end=end,
                maximum_relative_history_requirement=maximum_history,
                coverage_start=min(item.coverage_start for item in partitions),
                coverage_end=max(item.coverage_end for item in partitions),
                row_count=sum(item.row_count for item in partitions),
                partitions=partitions,
            )
            path = self._manifest_path(materialization_id, key)
            write_factor_manifest(path, manifest)
            manifests.append(manifest)
        return self._publish_result(
            context=context,
            materialization_id=materialization_id,
            definition_ids=definition_ids,
            start=start,
            end=end,
            maximum_history=maximum_history,
            manifests=tuple(manifests),
            reused=False,
            evaluation_stats=_combine_evaluation_stats(evaluation_stats),
        )

    def _load_exact(
        self,
        *,
        materialization_id: str,
        expected_keys: tuple[FactorDatasetKey, ...],
        materialization_document: Mapping[str, object],
    ) -> tuple[FactorDatasetRevisionManifest, ...] | None:
        paths = tuple(self._manifest_path(materialization_id, key) for key in expected_keys)
        if not all(path.is_file() for path in paths):
            return None
        manifests = tuple(load_factor_manifest(path) for path in paths)
        expected_range = materialization_document["materialization_session_range"]
        if not isinstance(expected_range, tuple) or len(expected_range) != 2:
            raise TypeError("Factor materialization identity range is malformed")
        for expected_key, manifest in zip(expected_keys, manifests, strict=True):
            if (
                manifest.dataset_key != expected_key
                or manifest.generation_fingerprint != materialization_id
                or _manifest_base_identity(manifest) != _base_identity(materialization_document)
                or (manifest.materialization_start, manifest.materialization_end) != expected_range
            ):
                raise FactorMaterializationError("factor_manifest_identity_collision")
            resolve_factor_revision(
                object_root=self._factor_root / "objects",
                manifest=manifest,
            )
        return manifests

    def _find_parent(
        self,
        *,
        key: FactorDatasetKey,
        materialization_document: Mapping[str, object],
        start: date,
        end: date,
    ) -> FactorDatasetRevisionManifest | None:
        candidates: list[FactorDatasetRevisionManifest] = []
        root = self._factor_root / "manifests"
        if not root.is_dir():
            return None
        expected_base = _base_identity(materialization_document)
        for path in root.glob(f"*/{key}.json"):
            manifest = load_factor_manifest(path)
            if (
                manifest.materialization_start == start
                and manifest.materialization_end < end
                and _manifest_base_identity(manifest) == expected_base
            ):
                resolve_factor_revision(
                    object_root=self._factor_root / "objects",
                    manifest=manifest,
                )
                candidates.append(manifest)
        return max(candidates, key=lambda item: item.materialization_end, default=None)

    def _publish_result(
        self,
        *,
        context: ResolvedRunContext,
        materialization_id: str,
        definition_ids: tuple[str, ...],
        start: date,
        end: date,
        maximum_history: int,
        manifests: tuple[FactorDatasetRevisionManifest, ...],
        reused: bool,
        evaluation_stats: EvaluationStats | None,
    ) -> FactorMaterializationResult:
        lineage_inputs = tuple(
            RevisionInput(
                input_kind="dataset_revision",
                input_id=item.dataset_revision_id,
                input_fingerprint=item.revision_fingerprint,
                role=item.dataset_role,
                ordinal=ordinal,
            )
            for ordinal, item in enumerate(context.dataset_bindings)
        )
        published: list[PublishedFactorDataset] = []
        for manifest in sorted(manifests, key=lambda item: item.dataset_key):
            revision_id = self._repository.publish_dataset_revision(
                cast(object, manifest),
                knowledge_cutoff_at=context.knowledge_cutoff_at,
                inputs=lineage_inputs,
            )
            parent_keys = set()
            if manifest.parent_revision_fingerprint is not None:
                parent = self._manifest_by_revision(manifest.parent_revision_fingerprint)
                parent_keys = {item.partition_key for item in parent.partitions}
            published.append(
                PublishedFactorDataset(
                    dataset_key=manifest.dataset_key,
                    dataset_revision_id=revision_id,
                    revision_fingerprint=manifest.revision_fingerprint,
                    manifest_path=self._manifest_path(materialization_id, manifest.dataset_key),
                    row_count=manifest.row_count,
                    partition_count=len(manifest.partitions),
                    reused_partition_count=sum(
                        item.partition_key in parent_keys for item in manifest.partitions
                    ),
                )
            )
        ids = tuple(sorted((item.dataset_revision_id for item in published), key=str))
        if context.factor_dataset_ids and context.factor_dataset_ids != ids:
            raise FactorMaterializationError(
                "run_context_factor_revisions_differ_from_materialized_revisions"
            )
        bound_context = context.bind_factor_dataset_ids(ids)
        return FactorMaterializationResult(
            materialization_id=materialization_id,
            factor_registry_fingerprint=load_factor_registry().fingerprint,
            definition_ids=definition_ids,
            materialization_start=start,
            materialization_end=end,
            maximum_relative_history_requirement=maximum_history,
            datasets=tuple(published),
            context=bound_context,
            reused=reused,
            evaluation_stats=evaluation_stats,
        )

    def _manifest_path(self, materialization_id: str, key: FactorDatasetKey) -> Path:
        return self._factor_root / "manifests" / materialization_id / f"{key}.json"

    def _manifest_by_revision(self, fingerprint: str) -> FactorDatasetRevisionManifest:
        matches = []
        for path in (self._factor_root / "manifests").glob("*/*.json"):
            item = load_factor_manifest(path)
            if item.revision_fingerprint == fingerprint:
                matches.append(item)
        if len(matches) != 1:
            raise FactorMaterializationError("factor_parent_revision_does_not_resolve_once")
        return matches[0]


def load_factor_dataset(result: FactorMaterializationResult, key: FactorDatasetKey) -> pd.DataFrame:
    publication = result.dataset(key)
    manifest = load_factor_manifest(publication.manifest_path)
    if manifest.revision_fingerprint != publication.revision_fingerprint:
        raise FactorMaterializationError("factor_result_manifest_identity_differs")
    return resolve_factor_revision(
        object_root=publication.manifest_path.parents[2] / "objects",
        manifest=manifest,
    )


def _output_frames(
    outputs: dict[str, pd.Series],
    *,
    runtime_by_definition: Mapping[str, FactorRuntimeInputs],
    definitions: tuple[FactorDefinition, ...],
    context: ResolvedRunContext,
    output_start: date,
    materialization_end: date,
) -> dict[FactorDatasetKey, pd.DataFrame]:
    result: dict[FactorDatasetKey, list[pd.DataFrame]] = {}
    by_id = {item.definition_id: item for item in definitions}
    for definition_id, raw in outputs.items():
        definition = by_id[definition_id]
        runtime = runtime_by_definition[definition_id]
        series = pd.to_numeric(raw, errors="coerce").astype("float64")
        series = series.replace([np.inf, -np.inf], np.nan)
        current_valid = definition_current_input_validity(
            runtime,
            definition=definition,
            output_index=series.index,
        )
        consecutive = _consecutive_true(current_valid)
        ready = consecutive > definition.history.required_history_sessions
        finite = series.notna() & np.isfinite(series)
        known = maximum_definition_availability(
            runtime,
            definition=definition,
            output_index=series.index,
            asset_pool_known_at=pd.Timestamp(context.knowledge_cutoff_at),
        )
        dates = pd.DatetimeIndex(series.index.get_level_values(1))
        selected = (dates.date >= output_start) & (dates.date <= materialization_end)
        series = series.loc[selected]
        current_valid = current_valid.loc[selected]
        ready = ready.loc[selected]
        finite = finite.loc[selected]
        known = known.loc[selected]
        if series.empty:
            continue
        reason = pd.Series("not_computable", index=series.index, dtype="object")
        reason.loc[~current_valid] = "missing_input"
        reason.loc[current_valid & ~ready] = "insufficient_history"
        reason.loc[current_valid & ready & ~finite] = "not_computable"
        key = _dataset_key(definition)
        frame = pd.DataFrame(
            {
                "factor_definition_id": definition_id,
                "session_date": pd.DatetimeIndex(series.index.get_level_values(1)),
                "value": series.where(finite & ready).to_numpy(dtype="float64"),
                "missing_reason": reason.where(~(finite & ready), None).to_numpy(),
                "known_at": pd.to_datetime(known, utc=True).to_numpy(),
            }
        )
        if key == "factor_value_daily":
            frame.insert(1, "security_sid", series.index.get_level_values(0).astype(str))
        else:
            frame = frame.sort_values("session_date", kind="mergesort").drop_duplicates(
                ["factor_definition_id", "session_date"], keep="last"
            )
        result.setdefault(key, []).append(frame)
    combined: dict[FactorDatasetKey, pd.DataFrame] = {}
    for key, frames in result.items():
        frame = pd.concat(frames, ignore_index=True)
        if frame.empty:
            raise FactorMaterializationError(f"factor_materialization_is_empty:{key}")
        combined[key] = frame
    return combined


def _consecutive_true(values: pd.Series) -> pd.Series:
    pieces: list[pd.Series] = []
    for _, group in values.groupby(level=0, sort=False):
        local = group.astype("bool")
        run = local.groupby((~local).cumsum()).cumsum().astype("int64")
        pieces.append(run)
    return pd.concat(pieces).reindex(values.index)


def _dataset_key(definition: FactorDefinition) -> FactorDatasetKey:
    return (
        "factor_value_daily"
        if definition.entity_axis == "security_panel"
        else "factor_context_value_daily"
    )


def _dataset_keys(definitions: tuple[FactorDefinition, ...]) -> tuple[FactorDatasetKey, ...]:
    return tuple(sorted({_dataset_key(item) for item in definitions}))


def _definition_runtime_groups(
    definitions: tuple[FactorDefinition, ...],
) -> tuple[tuple[frozenset[TradableAssetType] | None, tuple[FactorDefinition, ...]], ...]:
    grouped: dict[frozenset[TradableAssetType] | None, list[FactorDefinition]] = {}
    for definition in definitions:
        scope = (
            None
            if definition.entity_axis != "security_panel"
            else frozenset(
                item for item in definition.applicable_asset_types if item != "global_context"
            )
        )
        grouped.setdefault(scope, []).append(definition)
    return tuple(
        (
            scope,
            tuple(sorted(items, key=lambda item: item.definition_id)),
        )
        for scope, items in sorted(
            grouped.items(),
            key=lambda item: (
                item[0] is None,
                tuple(sorted(item[0] or ())),
            ),
        )
    )


def _combine_evaluation_stats(stats: list[EvaluationStats]) -> EvaluationStats:
    return EvaluationStats(
        unique_nodes=sum(item.unique_nodes for item in stats),
        cache_hits=sum(item.cache_hits for item in stats),
        requested_outputs=sum(item.requested_outputs for item in stats),
        requested_probe_outputs=sum(item.requested_probe_outputs for item in stats),
    )


def _reusable_partitions(
    parent: FactorDatasetRevisionManifest | None, *, before_year: int
) -> tuple[FactorRevisionPartition, ...]:
    if parent is None:
        return ()
    return tuple(item for item in parent.partitions if item.year < before_year)


def _base_identity(document: Mapping[str, object]) -> str:
    return sha256_hexdigest(
        {key: value for key, value in document.items() if key != "materialization_session_range"}
    )


def _manifest_base_identity(manifest: FactorDatasetRevisionManifest) -> str:
    document = {
        "schema": "migratory_bird.factor_materialization.v0.24",
        "usage_profile": manifest.usage_profile,
        "factor_registry_fingerprint": manifest.factor_registry_fingerprint,
        "selected_definition_ids_and_expression_fingerprints": tuple(
            (item.definition_id, item.expression_fingerprint)
            for item in manifest.definition_bindings
        ),
        "asset_pool_revision_id": uuid.UUID(manifest.asset_pool_revision_id),
        "data_binding_set_id": uuid.UUID(manifest.data_binding_set_id),
        "quality_gate_id": uuid.UUID(manifest.quality_gate_id),
        "input_dataset_revision_ids": tuple(
            uuid.UUID(item) for item in manifest.input_dataset_revision_ids
        ),
        "maximum_relative_history_requirement": (manifest.maximum_relative_history_requirement),
    }
    return sha256_hexdigest(document)


__all__ = [
    "FactorMaterializationError",
    "FactorMaterializationRequest",
    "FactorMaterializationResult",
    "FactorMaterializationService",
    "PublishedFactorDataset",
    "load_factor_dataset",
]
