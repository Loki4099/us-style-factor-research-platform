"""The sole MigratoryBird v0.24 Factor materialization path."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Protocol, cast

import numpy as np
import pandas as pd
from sqlalchemy import Engine

from style_rotation.config.runtime_release import runtime_contract_release
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.baseline import RevisionInput, V024BaselineRepository
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.experiment.run_context import ResolvedRunContext, ResolvedRunInputs
from style_rotation.factor.expression_runtime import EvaluationStats
from style_rotation.factor.incremental import (
    FactorImpactPlan,
    FactorImpactSource,
    PostgresFactorImpactSource,
    plan_factor_impact,
    reusable_factor_partitions,
    write_factor_impact_plan,
)
from style_rotation.factor.input import (
    FactorRuntimeInputs,
    build_factor_input_workspace,
    build_factor_runtime_inputs,
    definition_current_input_validity,
    definition_requires_full_history,
    factor_runtime_start,
    maximum_definition_availability,
)
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.library_contracts import (
    FactorDefinition,
    FactorRegistry,
    TradableAssetType,
)
from style_rotation.factor.revision import (
    FACTOR_SECURITY_BUCKET_COUNT,
    FactorDatasetKey,
    FactorDatasetRevisionManifest,
    FactorDefinitionRevisionBinding,
    FactorObjectVerifier,
    FactorRevisionPartition,
    factor_manifest_uses_bucket_policy,
    load_factor_manifest,
    publish_factor_partitions,
    resolve_factor_revision,
    verify_factor_revision_objects,
    write_factor_manifest,
)
from style_rotation.factor.series import (
    FactorSeriesIdentity,
    FactorSeriesRepository,
    FactorSeriesRevision,
    MemoryFactorSeriesRepository,
    PostgresFactorSeriesRepository,
    build_factor_series_revision,
    canonical_dependencies,
    factor_definition_semantic_fingerprint,
)
from style_rotation.runtime.reuse_cache import ByteFrameCache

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
    factor_definition_id: str
    dataset_key: FactorDatasetKey
    dataset_revision_id: uuid.UUID
    factor_series_id: uuid.UUID
    factor_series_revision_id: uuid.UUID
    revision_fingerprint: str
    manifest_path: Path
    row_count: int
    partition_count: int
    reused_partition_count: int
    recomputed_partition_count: int = 0
    impact_mode: str = "cache_reuse"
    impact_plan_fingerprint: str | None = None
    impact_plan_path: Path | None = None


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
    _object_verifier: FactorObjectVerifier = field(
        default_factory=FactorObjectVerifier, repr=False, compare=False
    )
    _decoded_partitions: MutableMapping[tuple[str, str], pd.DataFrame] = field(
        default_factory=ByteFrameCache, repr=False, compare=False
    )
    _assembled_datasets: MutableMapping[FactorDatasetKey, pd.DataFrame] = field(
        default_factory=ByteFrameCache, repr=False, compare=False
    )

    @property
    def dataset_revision_ids(self) -> tuple[uuid.UUID, ...]:
        return tuple(sorted((item.dataset_revision_id for item in self.datasets), key=str))

    def dataset(
        self,
        key: FactorDatasetKey,
        *,
        definition_id: str | None = None,
    ) -> PublishedFactorDataset:
        matches = tuple(
            item
            for item in self.datasets
            if item.dataset_key == key
            and (definition_id is None or item.factor_definition_id == definition_id)
        )
        if len(matches) != 1:
            raise LookupError(f"Factor materialization does not contain exactly one {key}")
        return matches[0]

    def datasets_for(self, key: FactorDatasetKey) -> tuple[PublishedFactorDataset, ...]:
        return tuple(item for item in self.datasets if item.dataset_key == key)


class FactorMaterializationService:
    """Compute or reuse one immutable, frequency-neutral Factor revision."""

    def __init__(
        self,
        repository: _DatasetRevisionPublisher,
        *,
        factor_root: Path,
        security_bucket_count: int = FACTOR_SECURITY_BUCKET_COUNT,
        series_repository: FactorSeriesRepository | None = None,
        impact_source: FactorImpactSource | None = None,
    ) -> None:
        if security_bucket_count < 1:
            raise ValueError("Factor Security bucket count must be positive")
        self._repository = repository
        self._factor_root = factor_root.resolve()
        self._security_bucket_count = security_bucket_count
        self._series_repository = series_repository or MemoryFactorSeriesRepository()
        self._impact_source = impact_source
        self._object_verifier = FactorObjectVerifier()

    @classmethod
    def from_engine(
        cls,
        engine: Engine,
        *,
        factor_root: Path,
        security_bucket_count: int = FACTOR_SECURITY_BUCKET_COUNT,
    ) -> FactorMaterializationService:
        """Use the one v0.24 PostgreSQL Dataset-revision publication lane."""

        root = factor_root.resolve()
        repository = cast(_DatasetRevisionPublisher, V024BaselineRepository(engine))
        return cls(
            repository,
            factor_root=root,
            security_bucket_count=security_bucket_count,
            series_repository=PostgresFactorSeriesRepository(engine, factor_root=root),
            impact_source=PostgresFactorImpactSource(engine),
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
        bindings_by_role = {item.dataset_role: item for item in context.dataset_bindings}
        # The immutable evidence can contain decades of per-asset dates. Hash it
        # once for this materialization, not once per formula in the same batch.
        valuation_fingerprint = (
            context.valuation_evidence_fingerprint if context.unified_valuation else None
        )
        valuation_sources = context.valuation_source_revisions if context.unified_valuation else ()
        identities = {
            item.definition_id: FactorSeriesIdentity.build(
                usage_profile=context.profile,
                universe_definition_id=context.universe_definition_id,
                factor_definition_id=item.definition_id,
                factor_definition_semantic_fingerprint=(
                    _factor_series_semantic_fingerprint(
                        context,
                        factor_definition_semantic_fingerprint(registry, item),
                        valuation_fingerprint=valuation_fingerprint,
                    )
                ),
            )
            for item in definitions
        }
        dependencies = {
            item.definition_id: canonical_dependencies(
                registry,
                item,
                bindings_by_role=bindings_by_role,
                valuation_sources=valuation_sources,
            )
            for item in definitions
        }
        from style_rotation.persistence.publication_lock import build_leases

        engine = getattr(self._repository, "_engine", None)
        keys = ("factor-build:" + str(v.factor_series_id) for v in identities.values())
        with build_leases(engine, keys):
            resolved: dict[str, FactorSeriesRevision] = {}
            validated_manifests: dict[str, FactorDatasetRevisionManifest] = {}
            physical_migration_parents: dict[
                str, tuple[FactorSeriesRevision, FactorDatasetRevisionManifest]
            ] = {}
            missing: list[FactorDefinition] = []
            for definition in definitions:
                revision = self._series_repository.find_compatible(
                    identity=identities[definition.definition_id],
                    asset_pool_revision_id=context.asset_pool_revision_id,
                    data_binding_set_id=context.data_binding_set_id,
                    quality_gate_id=context.quality_gate_id,
                    dependencies=dependencies[definition.definition_id],
                    required_start=start,
                    required_end=end,
                )
                if revision is None:
                    missing.append(definition)
                    continue
                manifest = self._validate_series_manifest(revision, definition=definition)
                if not factor_manifest_uses_bucket_policy(
                    manifest,
                    bucket_count=self._security_bucket_count,
                ):
                    missing.append(definition)
                    physical_migration_parents[definition.definition_id] = (
                        revision,
                        manifest,
                    )
                    continue
                validated_manifests[definition.definition_id] = manifest
                self._series_repository.publish_and_activate(
                    revision,
                    activation_channel=context.activation_channel,
                )
                resolved[definition.definition_id] = revision

            parents: dict[str, FactorSeriesRevision | None] = {}
            parent_manifests: dict[str, FactorDatasetRevisionManifest | None] = {}
            impact_plans: dict[str, tuple[FactorImpactPlan, Path]] = {}
            trading_sessions = _completed_sessions(inputs) if missing else ()
            for definition in missing:
                definition_id = definition.definition_id
                identity = identities[definition_id]
                definition_dependencies = dependencies[definition_id]
                migration_parent = physical_migration_parents.get(definition_id)
                parent: FactorSeriesRevision | None
                parent_manifest: FactorDatasetRevisionManifest | None
                if migration_parent is not None:
                    parent, parent_manifest = migration_parent
                else:
                    parent = self._series_repository.find_parent(
                        identity=identity,
                        asset_pool_revision_id=context.asset_pool_revision_id,
                        data_binding_set_id=context.data_binding_set_id,
                        quality_gate_id=context.quality_gate_id,
                        dependencies=definition_dependencies,
                        required_start=start,
                        required_end=end,
                    )
                    if parent is None:
                        parent = self._series_repository.find_lineage_parent(
                            identity=identity,
                            activation_channel=context.activation_channel,
                            required_start=start,
                            required_end=end,
                        )
                    parent_manifest = (
                        self._validate_series_manifest(parent, definition=definition)
                        if parent is not None
                        else None
                    )
                impact_plan = plan_factor_impact(
                    factor_series_id=identity.factor_series_id,
                    definition=definition,
                    requested_start=start,
                    requested_end=end,
                    current_asset_pool_revision_id=context.asset_pool_revision_id,
                    current_dependencies=definition_dependencies,
                    parent=parent,
                    parent_manifest=parent_manifest,
                    trading_sessions=trading_sessions,
                    usage_profile=context.profile,
                    impact_source=self._impact_source,
                    requires_full_history=definition_requires_full_history(registry, definition),
                    force_full_rebuild_reason=(
                        "physical_partition_policy_changed"
                        if parent_manifest is not None
                        and not factor_manifest_uses_bucket_policy(
                            parent_manifest,
                            bucket_count=self._security_bucket_count,
                        )
                        else None
                    ),
                )
                impact_plan_path = (
                    self._factor_root
                    / "impact-plans"
                    / str(identity.factor_series_id)
                    / f"{impact_plan.plan_fingerprint}.json"
                )
                write_factor_impact_plan(impact_plan_path, impact_plan)
                parents[definition_id] = parent
                parent_manifests[definition_id] = parent_manifest
                impact_plans[definition_id] = (impact_plan, impact_plan_path)

            evaluation_stats: list[EvaluationStats] = []
            reusable_by_definition = {
                item.definition_id: reusable_factor_partitions(
                    parent_manifests[item.definition_id],
                    impact_plans[item.definition_id][0],
                )
                for item in missing
            }
            staged_partitions: dict[str, list[FactorRevisionPartition]] = {
                key: list(value) for key, value in reusable_by_definition.items()
            }
            computable = tuple(
                item for item in missing if impact_plans[item.definition_id][0].affected_ranges
            )
            if computable:
                session_index = pd.DatetimeIndex(trading_sessions, name="session_date")
                workspace_start = min(
                    factor_runtime_start(
                        session_index,
                        computation_start=impact_plans[item.definition_id][0].computation_start,
                        definitions=(item,),
                        registry=registry,
                    )
                    for item in computable
                )
                workspace_end = max(
                    impact_plans[item.definition_id][0].computation_end for item in computable
                )
                workspace = build_factor_input_workspace(
                    inputs,
                    calculation_start=workspace_start,
                    calculation_end=workspace_end,
                )
            else:
                workspace = None
            for applicable_asset_types, scoped_definitions in _definition_runtime_groups(
                computable
            ):
                computation_start = min(
                    impact_plans[item.definition_id][0].computation_start
                    for item in scoped_definitions
                )
                computation_end = max(
                    impact_plans[item.definition_id][0].computation_end
                    for item in scoped_definitions
                )
                assert workspace is not None
                history_groups = _history_runtime_groups(
                    scoped_definitions,
                    registry=registry,
                    split_recursive=(computation_end.year - computation_start.year + 1 > 5),
                )
                for requires_full_history, runtime_definitions in history_groups:
                    group_start = min(
                        impact_plans[item.definition_id][0].computation_start
                        for item in runtime_definitions
                    )
                    group_end = max(
                        impact_plans[item.definition_id][0].computation_end
                        for item in runtime_definitions
                    )
                    chunks = _factor_computation_chunks(
                        workspace.calendar_sessions,
                        start=group_start,
                        end=group_end,
                        requires_full_history=requires_full_history,
                    )
                    for chunk_start, chunk_end in chunks:
                        calculation_start = factor_runtime_start(
                            workspace.calendar_sessions,
                            computation_start=chunk_start,
                            definitions=runtime_definitions,
                            registry=registry,
                        )
                        runtime = build_factor_runtime_inputs(
                            workspace,
                            registry=registry,
                            definitions=runtime_definitions,
                            applicable_asset_types=applicable_asset_types,
                            calculation_start=calculation_start,
                            calculation_end=chunk_end,
                        )
                        evaluated = runtime.evaluator.evaluate_definitions(runtime_definitions)
                        evaluation_stats.append(evaluated.stats)
                        for definition in runtime_definitions:
                            definition_id = definition.definition_id
                            impact_plan = impact_plans[definition_id][0]
                            selected_start = max(chunk_start, impact_plan.computation_start)
                            selected_end = min(chunk_end, impact_plan.computation_end)
                            if selected_end < selected_start:
                                continue
                            key = _dataset_key(definition)
                            frame = _output_frames(
                                {definition_id: evaluated.outputs[definition_id]},
                                runtime_by_definition={definition_id: runtime},
                                definitions=(definition,),
                                context=context,
                                output_start=chunk_start,
                                materialization_end=chunk_end,
                            )[key]
                            sessions = pd.to_datetime(frame["session_date"], errors="raise").dt.date
                            frame = frame.loc[
                                (frame["factor_definition_id"] == definition_id)
                                & (sessions >= selected_start)
                                & (sessions <= selected_end)
                            ].copy()
                            if frame.empty:
                                raise FactorMaterializationError(
                                    f"factor_computation_chunk_is_empty:{definition_id}"
                                )
                            source_fingerprints = tuple(
                                sorted(
                                    {
                                        item.revision_fingerprint
                                        for item in dependencies[definition_id]
                                    }
                                )
                            )
                            staged_partitions[definition_id].extend(
                                publish_factor_partitions(
                                    object_root=self._factor_root / "objects",
                                    dataset_key=key,
                                    frame=frame,
                                    source_fingerprints=source_fingerprints,
                                    security_bucket_count=self._security_bucket_count,
                                )
                            )
            data_catalog = DataContractsCatalog.model_validate_json(
                runtime_contract_release()
                .component_path("data_contracts")
                .read_text(encoding="utf-8")
            )
            dataset_contracts = {item.key: item for item in data_catalog.datasets}
            reused_partition_counts: dict[str, int] = {}
            for definition in missing:
                definition_id = definition.definition_id
                identity = identities[definition_id]
                definition_dependencies = dependencies[definition_id]
                publication_parent = parents[definition_id]
                publication_parent_manifest = parent_manifests[definition_id]
                impact_plan, impact_plan_path = impact_plans[definition_id]
                key = _dataset_key(definition)
                reused_partitions = reusable_by_definition[definition_id]
                partitions = tuple(
                    sorted(
                        staged_partitions[definition_id],
                        key=lambda item: item.partition_key,
                    )
                )
                if not partitions:
                    raise FactorMaterializationError(
                        f"factor_materialization_has_no_partitions:{definition_id}"
                    )
                contract = dataset_contracts[key]
                generation_fingerprint = sha256_hexdigest(
                    {
                        "schema": "migratory_bird.factor_series_generation.v0.24",
                        "factor_series_id": identity.factor_series_id,
                        "asset_pool_revision_id": context.asset_pool_revision_id,
                        "data_binding_set_id": context.data_binding_set_id,
                        "quality_gate_id": context.quality_gate_id,
                        "dependencies": tuple(
                            (
                                item.role,
                                item.dataset_revision_id,
                                item.revision_fingerprint,
                            )
                            for item in definition_dependencies
                        ),
                        "materialized_coverage": (
                            impact_plan.revision_start,
                            impact_plan.revision_end,
                        ),
                        "impact_plan_fingerprint": impact_plan.plan_fingerprint,
                        "factor_security_bucket_count": self._security_bucket_count,
                    }
                )
                manifest = FactorDatasetRevisionManifest(
                    dataset_key=key,
                    domain=key,
                    subject_identity=(
                        "security_sid" if key == "factor_value_daily" else "factor_definition_id"
                    ),
                    generation_fingerprint=generation_fingerprint,
                    parent_revision_fingerprint=(
                        publication_parent_manifest.revision_fingerprint
                        if publication_parent_manifest is not None
                        else None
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
                        sorted({str(item.dataset_revision_id) for item in definition_dependencies})
                    ),
                    definition_bindings=(
                        FactorDefinitionRevisionBinding(
                            definition_id=definition.definition_id,
                            expression_fingerprint=definition.expression_fingerprint,
                            required_history_sessions=(
                                definition.history.required_history_sessions
                            ),
                        ),
                    ),
                    materialization_start=impact_plan.revision_start,
                    materialization_end=impact_plan.revision_end,
                    maximum_relative_history_requirement=(
                        definition.history.required_history_sessions
                    ),
                    coverage_start=min(item.coverage_start for item in partitions),
                    coverage_end=max(item.coverage_end for item in partitions),
                    row_count=sum(item.row_count for item in partitions),
                    partitions=partitions,
                )
                _validate_incremental_partition_replacement(
                    plan=impact_plan,
                    parent=publication_parent_manifest,
                    partitions=partitions,
                )
                path = (
                    self._factor_root
                    / "series-manifests"
                    / str(identity.factor_series_id)
                    / f"{manifest.revision_fingerprint}.json"
                )
                write_factor_manifest(path, manifest)
                verify_factor_revision_objects(
                    object_root=self._factor_root / "objects",
                    manifest=manifest,
                    verifier=self._object_verifier.verify,
                )
                lineage_inputs = tuple(
                    RevisionInput(
                        input_kind="dataset_revision",
                        input_id=item.dataset_revision_id,
                        input_fingerprint=item.revision_fingerprint,
                        role=item.role,
                        ordinal=ordinal,
                    )
                    for ordinal, item in enumerate(definition_dependencies)
                )
                dataset_revision_id = self._repository.publish_dataset_revision(
                    cast(object, manifest),
                    knowledge_cutoff_at=context.input_knowledge_cutoff_at,
                    inputs=lineage_inputs,
                )
                revision = build_factor_series_revision(
                    identity=identity,
                    parent=publication_parent,
                    asset_pool_revision_id=context.asset_pool_revision_id,
                    data_binding_set_id=context.data_binding_set_id,
                    quality_gate_id=context.quality_gate_id,
                    factor_dataset_revision_id=dataset_revision_id,
                    dependencies=definition_dependencies,
                    coverage_start=manifest.coverage_start,
                    coverage_end=manifest.coverage_end,
                    partition_payload_hashes=tuple(
                        sorted({item.payload_hash for item in manifest.partitions})
                    ),
                    manifest_path=path,
                )
                self._series_repository.publish_and_activate(
                    revision,
                    activation_channel=context.activation_channel,
                )
                resolved[definition_id] = revision
                validated_manifests[definition_id] = manifest
                reused_partition_counts[definition_id] = len(reused_partitions)

            publications: list[PublishedFactorDataset] = []
            for definition in definitions:
                revision = resolved[definition.definition_id]
                publication_manifest = validated_manifests.get(definition.definition_id)
                if publication_manifest is None:
                    publication_manifest = self._validate_series_manifest(
                        revision,
                        definition=definition,
                    )
                    validated_manifests[definition.definition_id] = publication_manifest
                impact = impact_plans.get(definition.definition_id)
                publications.append(
                    PublishedFactorDataset(
                        factor_definition_id=definition.definition_id,
                        dataset_key=publication_manifest.dataset_key,
                        dataset_revision_id=revision.factor_dataset_revision_id,
                        factor_series_id=revision.identity.factor_series_id,
                        factor_series_revision_id=revision.factor_series_revision_id,
                        revision_fingerprint=publication_manifest.revision_fingerprint,
                        manifest_path=revision.manifest_path,
                        row_count=publication_manifest.row_count,
                        partition_count=len(publication_manifest.partitions),
                        reused_partition_count=(
                            len(publication_manifest.partitions)
                            if definition.definition_id not in reused_partition_counts
                            else reused_partition_counts[definition.definition_id]
                        ),
                        recomputed_partition_count=(
                            0
                            if impact is None
                            else len(publication_manifest.partitions)
                            - reused_partition_counts[definition.definition_id]
                        ),
                        impact_mode=("cache_reuse" if impact is None else impact[0].mode),
                        impact_plan_fingerprint=(
                            None if impact is None else impact[0].plan_fingerprint
                        ),
                        impact_plan_path=(None if impact is None else impact[1]),
                    )
                )
            dataset_revision_ids = tuple(
                sorted((item.dataset_revision_id for item in publications), key=str)
            )
            if context.factor_dataset_ids and context.factor_dataset_ids != dataset_revision_ids:
                raise FactorMaterializationError(
                    "run_context_factor_revisions_differ_from_materialized_revisions"
                )
            bound_context = context.bind_factor_dataset_ids(dataset_revision_ids)
            materialization_id = sha256_hexdigest(
                {
                    "schema": "migratory_bird.factor_request_assembly.v0.24",
                    "usage_profile": context.profile,
                    "asset_pool_revision_id": context.asset_pool_revision_id,
                    "selected_series_revisions": tuple(
                        (
                            item.factor_definition_id,
                            item.factor_series_revision_id,
                        )
                        for item in publications
                    ),
                    "requested_coverage": (start, end),
                }
            )
            return FactorMaterializationResult(
                materialization_id=materialization_id,
                factor_registry_fingerprint=registry.fingerprint,
                definition_ids=definition_ids,
                materialization_start=start,
                materialization_end=end,
                maximum_relative_history_requirement=maximum_history,
                datasets=tuple(publications),
                context=bound_context,
                reused=not missing,
                evaluation_stats=(
                    _combine_evaluation_stats(evaluation_stats) if evaluation_stats else None
                ),
                _object_verifier=self._object_verifier,
            )

    def _validate_series_manifest(
        self,
        revision: FactorSeriesRevision,
        *,
        definition: FactorDefinition,
    ) -> FactorDatasetRevisionManifest:
        manifest = load_factor_manifest(revision.manifest_path)
        if (
            manifest.usage_profile != revision.identity.usage_profile
            or manifest.asset_pool_revision_id != str(revision.asset_pool_revision_id)
            or manifest.data_binding_set_id != str(revision.data_binding_set_id)
            or manifest.quality_gate_id != str(revision.quality_gate_id)
            or tuple(item.definition_id for item in manifest.definition_bindings)
            != (definition.definition_id,)
            or manifest.definition_bindings[0].expression_fingerprint
            != definition.expression_fingerprint
            or manifest.coverage_start != revision.coverage_start
            or manifest.coverage_end != revision.coverage_end
            or tuple(sorted({item.payload_hash for item in manifest.partitions}))
            != revision.partition_payload_hashes
        ):
            raise FactorMaterializationError("factor_series_manifest_identity_differs")
        verify_factor_revision_objects(
            object_root=self._factor_root / "objects",
            manifest=manifest,
            verifier=self._object_verifier.verify,
        )
        return manifest


def load_factor_dataset(result: FactorMaterializationResult, key: FactorDatasetKey) -> pd.DataFrame:
    cached = result._assembled_datasets.get(key)
    if cached is not None:
        return cached.copy(deep=True)
    publications = result.datasets_for(key)
    if not publications:
        raise LookupError(f"Factor materialization does not contain {key}")
    frames: list[pd.DataFrame] = []
    for publication in publications:
        manifest = load_factor_manifest(publication.manifest_path)
        if manifest.revision_fingerprint != publication.revision_fingerprint or tuple(
            item.definition_id for item in manifest.definition_bindings
        ) != (publication.factor_definition_id,):
            raise FactorMaterializationError("factor_result_manifest_identity_differs")
        frames.append(
            resolve_factor_revision(
                object_root=publication.manifest_path.parents[2] / "objects",
                manifest=manifest,
                start=result.materialization_start,
                end=result.materialization_end,
                verifier=result._object_verifier.verify,
                decoded_partitions=result._decoded_partitions,
            )
        )
    combined = pd.concat(frames, ignore_index=True)
    if combined.empty:
        raise FactorMaterializationError("factor_series_assembly_is_empty_in_requested_window")
    keys = [
        "factor_definition_id",
        *(["security_sid"] if key == "factor_value_daily" else []),
        "session_date",
    ]
    if combined.duplicated(keys).any():
        raise FactorMaterializationError("factor_series_assembly_has_duplicate_rows")
    assembled = combined.sort_values(keys, kind="mergesort").reset_index(drop=True)
    result._assembled_datasets[key] = assembled
    return assembled.copy(deep=True)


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
            asset_pool_known_at=pd.Timestamp(context.input_knowledge_cutoff_at),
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


def _history_runtime_groups(
    definitions: tuple[FactorDefinition, ...],
    *,
    registry: FactorRegistry,
    split_recursive: bool,
) -> tuple[tuple[bool, tuple[FactorDefinition, ...]], ...]:
    if not split_recursive:
        return (
            (
                any(definition_requires_full_history(registry, item) for item in definitions),
                definitions,
            ),
        )
    grouped: dict[bool, list[FactorDefinition]] = {}
    for definition in definitions:
        grouped.setdefault(definition_requires_full_history(registry, definition), []).append(
            definition
        )
    return tuple(
        (key, tuple(sorted(items, key=lambda item: item.definition_id)))
        for key, items in sorted(grouped.items())
    )


def _factor_computation_chunks(
    calendar_sessions: pd.DatetimeIndex,
    *,
    start: date,
    end: date,
    requires_full_history: bool,
) -> tuple[tuple[date, date], ...]:
    selected = calendar_sessions[
        (calendar_sessions >= pd.Timestamp(start)) & (calendar_sessions <= pd.Timestamp(end))
    ]
    if selected.empty:
        raise FactorMaterializationError("factor_computation_window_has_no_sessions")
    if requires_full_history:
        return ((selected[0].date(), selected[-1].date()),)
    years = sorted(set(int(item) for item in selected.year))
    chunks: list[tuple[date, date]] = []
    for offset in range(0, len(years), 5):
        year_group = set(years[offset : offset + 5])
        sessions = selected[[int(item) in year_group for item in selected.year]]
        chunks.append((sessions[0].date(), sessions[-1].date()))
    return tuple(chunks)


def _factor_series_semantic_fingerprint(
    context: ResolvedRunContext,
    definition_semantic_fingerprint: str,
    *,
    valuation_fingerprint: str | None = None,
) -> str:
    """Separate full-universe and fixed-subset Factor Series populations.

    ``all_pool`` deliberately omits the current Security list: its population is
    governed by the versioned Universe and Asset Pool revisions, so the stable
    series can continue across membership changes.  A fixed subset is a distinct
    calculation population and therefore carries its canonical Security IDs.
    """

    selected_security_sids = (
        context.available_security_sids if context.asset_selection_mode == "subset" else ()
    )
    return sha256_hexdigest(
        {
            "schema": "migratory_bird.factor_series_population_semantics.v0.24.1",
            "input_availability_policy": "history_envelope_and_native_missing_close_v2",
            "factor_definition_semantic_fingerprint": definition_semantic_fingerprint,
            "asset_selection_mode": context.asset_selection_mode,
            "selected_security_sids": selected_security_sids,
            # During migration do not reuse profile-era or differently stitched
            # Factor partitions, even when their legacy binding has not changed.
            **(
                {
                    "unified_valuation_evidence": valuation_fingerprint
                    or context.valuation_evidence_fingerprint
                }
                if context.unified_valuation
                else {}
            ),
        }
    )


def _combine_evaluation_stats(stats: list[EvaluationStats]) -> EvaluationStats:
    return EvaluationStats(
        unique_nodes=sum(item.unique_nodes for item in stats),
        cache_hits=sum(item.cache_hits for item in stats),
        requested_outputs=sum(item.requested_outputs for item in stats),
        requested_probe_outputs=sum(item.requested_probe_outputs for item in stats),
        evaluated_rows=sum(item.evaluated_rows for item in stats),
        input_series=sum(item.input_series for item in stats),
    )


def _completed_sessions(inputs: ResolvedRunInputs) -> tuple[date, ...]:
    try:
        frame = inputs.frame("calendar")
        sessions = pd.to_datetime(frame["session_date"], errors="raise").dt.date
    except (KeyError, TypeError) as error:
        raise FactorMaterializationError("factor_incremental_plan_requires_calendar") from error
    result = tuple(sorted(set(sessions)))
    if not result:
        raise FactorMaterializationError("factor_incremental_plan_calendar_is_empty")
    return result


def _validate_incremental_partition_replacement(
    *,
    plan: FactorImpactPlan,
    parent: FactorDatasetRevisionManifest | None,
    partitions: tuple[FactorRevisionPartition, ...],
) -> None:
    observed = {item.partition_key for item in partitions}
    if not set(plan.reusable_partition_keys).issubset(observed):
        raise FactorMaterializationError("factor_incremental_reuse_partition_is_missing")
    if parent is not None and not set(plan.affected_parent_partition_keys).issubset(observed):
        raise FactorMaterializationError("factor_incremental_affected_partition_was_not_replaced")
    if max(item.coverage_end for item in partitions) < plan.revision_end:
        raise FactorMaterializationError("factor_incremental_revision_did_not_reach_planned_end")


__all__ = [
    "FactorMaterializationError",
    "FactorMaterializationRequest",
    "FactorMaterializationResult",
    "FactorMaterializationService",
    "PublishedFactorDataset",
    "load_factor_dataset",
]
