"""Deterministic incremental-impact plans for v0.24 Factor Series revisions."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, Protocol

from sqlalchemy import Engine, select
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import FactorDefinition
from style_rotation.factor.revision import (
    FactorDatasetRevisionManifest,
    FactorRevisionPartition,
)
from style_rotation.factor.series import FactorDependency, FactorSeriesRevision
from style_rotation.persistence.v024_schema import V024_METADATA

ImpactMode = Literal[
    "full_rebuild",
    "append",
    "historical_revision",
    "metadata_only",
]
DependencyChangeKind = Literal["append", "historical_revision", "metadata_only"]

_DATASET_REVISION = V024_METADATA.tables["data.dataset_revision"]
_DATASET_PARTITION = V024_METADATA.tables["data.dataset_revision_partition"]
_ASSET_POOL = V024_METADATA.tables["data.asset_pool_release"]
_RESEARCH_ELIGIBILITY = V024_METADATA.tables["data.research_eligibility_interval"]
_PRODUCTION_ELIGIBILITY = V024_METADATA.tables["data.production_eligibility_snapshot"]


@dataclass(frozen=True, slots=True, order=True)
class ImpactRange:
    start: date
    end: date

    def __post_init__(self) -> None:
        if self.end < self.start:
            raise ValueError("Factor impact range is reversed")

    def intersects(self, start: date, end: date) -> bool:
        return self.start <= end and self.end >= start


@dataclass(frozen=True, slots=True)
class DependencyRevisionImpact:
    role: str
    previous_dataset_revision_id: uuid.UUID
    current_dataset_revision_id: uuid.UUID
    change_kind: DependencyChangeKind
    affected_ranges: tuple[ImpactRange, ...]
    changed_partition_keys: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.role:
            raise ValueError("Factor dependency impact role is empty")
        if self.affected_ranges != _merge_ranges(self.affected_ranges):
            raise ValueError("Factor dependency impact ranges are not canonical")
        if self.changed_partition_keys != tuple(sorted(set(self.changed_partition_keys))):
            raise ValueError("Factor dependency impact partition keys are not canonical")
        if self.change_kind == "metadata_only" and self.affected_ranges:
            raise ValueError("Metadata-only dependency change cannot affect rows")


@dataclass(frozen=True, slots=True)
class FactorImpactPlan:
    factor_series_id: uuid.UUID
    parent_factor_series_revision_id: uuid.UUID | None
    target_asset_pool_revision_id: uuid.UUID
    target_dependencies: tuple[FactorDependency, ...]
    mode: ImpactMode
    revision_start: date
    revision_end: date
    computation_start: date
    computation_end: date
    affected_ranges: tuple[ImpactRange, ...]
    reusable_partition_keys: tuple[str, ...]
    affected_parent_partition_keys: tuple[str, ...]
    dependency_impacts: tuple[DependencyRevisionImpact, ...]
    reason_codes: tuple[str, ...]

    def __post_init__(self) -> None:
        if not (
            self.revision_start
            <= self.computation_start
            <= self.computation_end
            <= self.revision_end
        ):
            raise ValueError("Factor impact computation escaped revision coverage")
        if self.affected_ranges != _merge_ranges(self.affected_ranges):
            raise ValueError("Factor impact plan ranges are not canonical")
        if self.reusable_partition_keys != tuple(sorted(set(self.reusable_partition_keys))):
            raise ValueError("Factor reusable partition keys are not canonical")
        if self.affected_parent_partition_keys != tuple(
            sorted(set(self.affected_parent_partition_keys))
        ):
            raise ValueError("Factor affected partition keys are not canonical")
        if set(self.reusable_partition_keys).intersection(self.affected_parent_partition_keys):
            raise ValueError("Factor partition cannot be both reusable and affected")
        if self.dependency_impacts != tuple(
            sorted(self.dependency_impacts, key=lambda item: item.role)
        ):
            raise ValueError("Factor dependency impacts are not canonical")
        if self.target_dependencies != tuple(
            sorted(self.target_dependencies, key=lambda item: item.role)
        ):
            raise ValueError("Factor target dependencies are not canonical")
        if self.reason_codes != tuple(sorted(set(self.reason_codes))):
            raise ValueError("Factor impact reasons are not canonical")

    @property
    def plan_fingerprint(self) -> str:
        return sha256_hexdigest(self.identity_document())

    def identity_document(self) -> dict[str, object]:
        return {
            "schema": "migratory_bird.factor_impact_plan.v0.24",
            "factor_series_id": self.factor_series_id,
            "parent_factor_series_revision_id": self.parent_factor_series_revision_id,
            "target_asset_pool_revision_id": self.target_asset_pool_revision_id,
            "target_dependencies": tuple(
                (item.role, item.dataset_revision_id, item.revision_fingerprint)
                for item in self.target_dependencies
            ),
            "mode": self.mode,
            "revision_coverage": (self.revision_start, self.revision_end),
            "computation_coverage": (self.computation_start, self.computation_end),
            "affected_ranges": tuple((item.start, item.end) for item in self.affected_ranges),
            "reusable_partition_keys": self.reusable_partition_keys,
            "affected_parent_partition_keys": self.affected_parent_partition_keys,
            "dependency_impacts": tuple(
                {
                    "role": item.role,
                    "previous_dataset_revision_id": item.previous_dataset_revision_id,
                    "current_dataset_revision_id": item.current_dataset_revision_id,
                    "change_kind": item.change_kind,
                    "affected_ranges": tuple(
                        (scope.start, scope.end) for scope in item.affected_ranges
                    ),
                    "changed_partition_keys": item.changed_partition_keys,
                }
                for item in self.dependency_impacts
            ),
            "reason_codes": self.reason_codes,
        }

    def serializable_document(self) -> dict[str, object]:
        return {
            "schema": "migratory_bird.factor_impact_plan.v0.24",
            "plan_fingerprint": self.plan_fingerprint,
            "factor_series_id": str(self.factor_series_id),
            "parent_factor_series_revision_id": (
                str(self.parent_factor_series_revision_id)
                if self.parent_factor_series_revision_id is not None
                else None
            ),
            "target_asset_pool_revision_id": str(self.target_asset_pool_revision_id),
            "target_dependencies": [
                {
                    "role": item.role,
                    "dataset_revision_id": str(item.dataset_revision_id),
                    "revision_fingerprint": item.revision_fingerprint,
                }
                for item in self.target_dependencies
            ],
            "mode": self.mode,
            "revision_start": self.revision_start.isoformat(),
            "revision_end": self.revision_end.isoformat(),
            "computation_start": self.computation_start.isoformat(),
            "computation_end": self.computation_end.isoformat(),
            "affected_ranges": [
                {"start": item.start.isoformat(), "end": item.end.isoformat()}
                for item in self.affected_ranges
            ],
            "reusable_partition_keys": list(self.reusable_partition_keys),
            "affected_parent_partition_keys": list(self.affected_parent_partition_keys),
            "dependency_impacts": [
                {
                    "role": item.role,
                    "previous_dataset_revision_id": str(item.previous_dataset_revision_id),
                    "current_dataset_revision_id": str(item.current_dataset_revision_id),
                    "change_kind": item.change_kind,
                    "affected_ranges": [
                        {"start": scope.start.isoformat(), "end": scope.end.isoformat()}
                        for scope in item.affected_ranges
                    ],
                    "changed_partition_keys": list(item.changed_partition_keys),
                }
                for item in self.dependency_impacts
            ],
            "reason_codes": list(self.reason_codes),
        }


class FactorImpactSource(Protocol):
    """Minimal lineage surface required by the Factor impact planner."""

    def dependency_change(
        self,
        previous: FactorDependency,
        current: FactorDependency,
    ) -> DependencyRevisionImpact: ...

    def asset_pool_population_equivalent(
        self,
        *,
        previous_asset_pool_revision_id: uuid.UUID,
        current_asset_pool_revision_id: uuid.UUID,
        usage_profile: str,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class _DatasetPartitionState:
    partition_key: str
    payload_hash: str
    coverage_start: date
    coverage_end: date


@dataclass(frozen=True, slots=True)
class _DatasetRevisionState:
    dataset_revision_id: uuid.UUID
    dataset_key: str
    parent_revision_id: uuid.UUID | None
    revision_fingerprint: str
    coverage_start: date
    coverage_end: date
    partitions: tuple[_DatasetPartitionState, ...]


class PostgresFactorImpactSource:
    """Resolve immutable Dataset ancestry and Asset Pool population from PostgreSQL."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def dependency_change(
        self,
        previous: FactorDependency,
        current: FactorDependency,
    ) -> DependencyRevisionImpact:
        if previous.role != current.role:
            raise ValueError("Factor dependency roles differ")
        if previous.dataset_revision_id == current.dataset_revision_id:
            if previous.revision_fingerprint != current.revision_fingerprint:
                raise ValueError("Dataset revision identity has conflicting fingerprints")
            return DependencyRevisionImpact(
                role=current.role,
                previous_dataset_revision_id=previous.dataset_revision_id,
                current_dataset_revision_id=current.dataset_revision_id,
                change_kind="metadata_only",
                affected_ranges=(),
                changed_partition_keys=(),
            )

        current_state = self._load_dataset_revision(
            current.dataset_revision_id,
            expected_fingerprint=current.revision_fingerprint,
        )
        cursor = current_state
        ranges: list[ImpactRange] = []
        changed_keys: set[str] = set()
        append_only = True
        visited: set[uuid.UUID] = set()
        while cursor.dataset_revision_id != previous.dataset_revision_id:
            if cursor.dataset_revision_id in visited or cursor.parent_revision_id is None:
                raise ValueError("Current Dataset revision is not descended from the Factor parent")
            visited.add(cursor.dataset_revision_id)
            parent = self._load_dataset_revision(cursor.parent_revision_id)
            if parent.dataset_key != cursor.dataset_key:
                raise ValueError("Dataset revision ancestry crosses Dataset definitions")
            edge_ranges, edge_keys, edge_append_only = _dataset_edge_impact(parent, cursor)
            ranges.extend(edge_ranges)
            changed_keys.update(edge_keys)
            append_only = append_only and edge_append_only
            cursor = parent
        if cursor.revision_fingerprint != previous.revision_fingerprint:
            raise ValueError("Factor parent dependency fingerprint differs from Dataset ancestry")
        merged = _merge_ranges(tuple(ranges))
        kind: DependencyChangeKind
        if not merged:
            kind = "metadata_only"
        elif append_only:
            kind = "append"
        else:
            kind = "historical_revision"
        return DependencyRevisionImpact(
            role=current.role,
            previous_dataset_revision_id=previous.dataset_revision_id,
            current_dataset_revision_id=current.dataset_revision_id,
            change_kind=kind,
            affected_ranges=merged,
            changed_partition_keys=tuple(sorted(changed_keys)),
        )

    def asset_pool_population_equivalent(
        self,
        *,
        previous_asset_pool_revision_id: uuid.UUID,
        current_asset_pool_revision_id: uuid.UUID,
        usage_profile: str,
    ) -> bool:
        if previous_asset_pool_revision_id == current_asset_pool_revision_id:
            return True
        with self._engine.connect() as connection:
            releases = tuple(
                connection.execute(
                    select(
                        _ASSET_POOL.c.asset_pool_revision_id,
                        _ASSET_POOL.c.usage_profile,
                        _ASSET_POOL.c.universe_definition_id,
                        _ASSET_POOL.c.membership_revision_id,
                    ).where(
                        _ASSET_POOL.c.asset_pool_revision_id.in_(
                            (
                                previous_asset_pool_revision_id,
                                current_asset_pool_revision_id,
                            )
                        )
                    )
                ).mappings()
            )
            if len(releases) != 2:
                return False
            by_id = {item["asset_pool_revision_id"]: item for item in releases}
            previous = by_id.get(previous_asset_pool_revision_id)
            current = by_id.get(current_asset_pool_revision_id)
            if previous is None or current is None:
                return False
            if (
                previous["usage_profile"] != usage_profile
                or current["usage_profile"] != usage_profile
                or previous["universe_definition_id"] != current["universe_definition_id"]
                or previous["membership_revision_id"] != current["membership_revision_id"]
            ):
                return False
            return self._eligibility_fingerprint(
                connection,
                asset_pool_revision_id=previous_asset_pool_revision_id,
                usage_profile=usage_profile,
            ) == self._eligibility_fingerprint(
                connection,
                asset_pool_revision_id=current_asset_pool_revision_id,
                usage_profile=usage_profile,
            )

    def _load_dataset_revision(
        self,
        dataset_revision_id: uuid.UUID,
        *,
        expected_fingerprint: str | None = None,
    ) -> _DatasetRevisionState:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    select(_DATASET_REVISION).where(
                        _DATASET_REVISION.c.dataset_revision_id == dataset_revision_id
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise LookupError("Dataset revision is absent from PostgreSQL lineage")
            if (
                expected_fingerprint is not None
                and row["revision_fingerprint"] != expected_fingerprint
            ):
                raise ValueError("Dataset revision fingerprint differs from Factor dependency")
            partition_rows = tuple(
                connection.execute(
                    select(_DATASET_PARTITION)
                    .where(_DATASET_PARTITION.c.dataset_revision_id == dataset_revision_id)
                    .order_by(_DATASET_PARTITION.c.partition_key)
                ).mappings()
            )
        if not partition_rows:
            raise ValueError("Dataset revision has no registered partitions")
        return _DatasetRevisionState(
            dataset_revision_id=dataset_revision_id,
            dataset_key=str(row["dataset_key"]),
            parent_revision_id=row["parent_revision_id"],
            revision_fingerprint=str(row["revision_fingerprint"]),
            coverage_start=row["coverage_start"],
            coverage_end=row["coverage_end"],
            partitions=tuple(
                _DatasetPartitionState(
                    partition_key=str(item["partition_key"]),
                    payload_hash=str(item["payload_hash"]),
                    coverage_start=item["coverage_start"],
                    coverage_end=item["coverage_end"],
                )
                for item in partition_rows
            ),
        )

    @staticmethod
    def _eligibility_fingerprint(
        connection: Connection,
        *,
        asset_pool_revision_id: uuid.UUID,
        usage_profile: str,
    ) -> str:
        if usage_profile == "research_backtest":
            columns: tuple[Any, ...] = (
                _RESEARCH_ELIGIBILITY.c.security_sid,
                _RESEARCH_ELIGIBILITY.c.listing_sid,
                _RESEARCH_ELIGIBILITY.c.effective_from,
                _RESEARCH_ELIGIBILITY.c.effective_to,
                _RESEARCH_ELIGIBILITY.c.is_member,
                _RESEARCH_ELIGIBILITY.c.is_warmup_ready,
                _RESEARCH_ELIGIBILITY.c.is_selectable,
                _RESEARCH_ELIGIBILITY.c.is_tradable,
                _RESEARCH_ELIGIBILITY.c.valuation_state,
                _RESEARCH_ELIGIBILITY.c.reason_codes,
            )
            table = _RESEARCH_ELIGIBILITY
        elif usage_profile == "production_current":
            columns = (
                _PRODUCTION_ELIGIBILITY.c.security_sid,
                _PRODUCTION_ELIGIBILITY.c.listing_sid,
                _PRODUCTION_ELIGIBILITY.c.is_current_member,
                _PRODUCTION_ELIGIBILITY.c.is_quotable,
                _PRODUCTION_ELIGIBILITY.c.is_tradable,
                _PRODUCTION_ELIGIBILITY.c.freshness_state,
                _PRODUCTION_ELIGIBILITY.c.reason_codes,
            )
            table = _PRODUCTION_ELIGIBILITY
        else:
            raise ValueError("Unknown Factor usage profile")
        rows = tuple(
            connection.execute(
                select(*columns)
                .where(table.c.asset_pool_revision_id == asset_pool_revision_id)
                .order_by(table.c.security_sid)
            ).mappings()
        )
        return sha256_hexdigest(tuple(dict(item) for item in rows))


def plan_factor_impact(
    *,
    factor_series_id: uuid.UUID,
    definition: FactorDefinition,
    requested_start: date,
    requested_end: date,
    current_asset_pool_revision_id: uuid.UUID,
    current_dependencies: tuple[FactorDependency, ...],
    parent: FactorSeriesRevision | None,
    parent_manifest: FactorDatasetRevisionManifest | None,
    trading_sessions: Sequence[date],
    usage_profile: str,
    impact_source: FactorImpactSource | None,
    requires_full_history: bool = False,
    force_full_rebuild_reason: str | None = None,
) -> FactorImpactPlan:
    """Plan a safe immutable child revision without weakening exact-lineage reads."""

    sessions = tuple(sorted(set(trading_sessions)))
    if not sessions:
        raise ValueError("Factor impact planning requires completed trading sessions")
    if requested_end < requested_start:
        raise ValueError("Factor impact requested range is reversed")
    if (parent is None) != (parent_manifest is None):
        raise ValueError("Factor impact parent revision and manifest must be paired")
    if force_full_rebuild_reason is not None:
        if parent is None:
            raise ValueError("Forced Factor rebuild requires a lineage parent")
        return _full_rebuild_plan(
            factor_series_id=factor_series_id,
            target_asset_pool_revision_id=current_asset_pool_revision_id,
            target_dependencies=current_dependencies,
            requested_start=requested_start,
            requested_end=requested_end,
            parent=parent,
            reason_codes=(force_full_rebuild_reason,),
        )
    if parent is None or parent_manifest is None:
        return _full_rebuild_plan(
            factor_series_id=factor_series_id,
            target_asset_pool_revision_id=current_asset_pool_revision_id,
            target_dependencies=current_dependencies,
            requested_start=requested_start,
            requested_end=requested_end,
            reason_codes=("no_compatible_parent_revision",),
        )
    if parent.coverage_start > requested_start or parent.coverage_end > requested_end:
        return _full_rebuild_plan(
            factor_series_id=factor_series_id,
            target_asset_pool_revision_id=current_asset_pool_revision_id,
            target_dependencies=current_dependencies,
            requested_start=requested_start,
            requested_end=requested_end,
            parent=parent,
            reason_codes=("parent_coverage_is_not_a_safe_prefix",),
        )

    revision_start = parent.coverage_start
    revision_end = requested_end
    same_dependencies = parent.dependencies == current_dependencies
    same_pool = parent.asset_pool_revision_id == current_asset_pool_revision_id
    if same_dependencies and same_pool:
        if parent.coverage_end >= revision_end:
            ranges: tuple[ImpactRange, ...] = ()
            mode: ImpactMode = "metadata_only"
        else:
            ranges = (
                ImpactRange(
                    start=max(
                        revision_start,
                        _open_extension_start(parent.coverage_end, revision_end),
                    ),
                    end=revision_end,
                ),
            )
            mode = "append"
        return _partition_plan(
            factor_series_id=factor_series_id,
            target_asset_pool_revision_id=current_asset_pool_revision_id,
            target_dependencies=current_dependencies,
            parent=parent,
            parent_manifest=parent_manifest,
            mode=mode,
            revision_start=revision_start,
            revision_end=revision_end,
            affected_ranges=ranges,
            dependency_impacts=(),
            reason_codes=("exact_dependency_coverage_extension",),
        )

    if impact_source is None:
        return _full_rebuild_plan(
            factor_series_id=factor_series_id,
            target_asset_pool_revision_id=current_asset_pool_revision_id,
            target_dependencies=current_dependencies,
            requested_start=requested_start,
            requested_end=requested_end,
            parent=parent,
            reason_codes=("dataset_lineage_evidence_unavailable",),
        )
    if not impact_source.asset_pool_population_equivalent(
        previous_asset_pool_revision_id=parent.asset_pool_revision_id,
        current_asset_pool_revision_id=current_asset_pool_revision_id,
        usage_profile=usage_profile,
    ):
        return _full_rebuild_plan(
            factor_series_id=factor_series_id,
            target_asset_pool_revision_id=current_asset_pool_revision_id,
            target_dependencies=current_dependencies,
            requested_start=requested_start,
            requested_end=requested_end,
            parent=parent,
            reason_codes=("asset_pool_population_changed_or_unproven",),
        )
    previous_by_role = {item.role: item for item in parent.dependencies}
    current_by_role = {item.role: item for item in current_dependencies}
    if set(previous_by_role) != set(current_by_role):
        return _full_rebuild_plan(
            factor_series_id=factor_series_id,
            target_asset_pool_revision_id=current_asset_pool_revision_id,
            target_dependencies=current_dependencies,
            requested_start=requested_start,
            requested_end=requested_end,
            parent=parent,
            reason_codes=("factor_dependency_roles_changed",),
        )

    impacts: list[DependencyRevisionImpact] = []
    try:
        for role in sorted(current_by_role):
            previous = previous_by_role[role]
            current = current_by_role[role]
            if previous == current:
                continue
            impacts.append(impact_source.dependency_change(previous, current))
    except (LookupError, ValueError):
        return _full_rebuild_plan(
            factor_series_id=factor_series_id,
            target_asset_pool_revision_id=current_asset_pool_revision_id,
            target_dependencies=current_dependencies,
            requested_start=requested_start,
            requested_end=requested_end,
            parent=parent,
            reason_codes=("dataset_ancestry_changed_or_unproven",),
        )

    propagated: list[ImpactRange] = []
    for impact in impacts:
        for scope in impact.affected_ranges:
            if scope.start > revision_end:
                continue
            propagated.append(
                ImpactRange(
                    start=scope.start,
                    end=(
                        revision_end
                        if impact.role == "calendar"
                        or (
                            requires_full_history
                            and impact.change_kind == "historical_revision"
                        )
                        else _advance_sessions(
                            scope.end,
                            definition.history.required_history_sessions,
                            sessions,
                            ceiling=revision_end,
                        )
                    ),
                )
            )
    if parent.coverage_end < revision_end:
        propagated.append(
            ImpactRange(
                start=max(
                    revision_start,
                    _open_extension_start(parent.coverage_end, revision_end),
                ),
                end=revision_end,
            )
        )
    ranges = _clip_ranges(
        _merge_ranges(tuple(propagated)),
        start=revision_start,
        end=revision_end,
    )
    kinds = {item.change_kind for item in impacts}
    if not ranges:
        mode = "metadata_only"
    elif "historical_revision" in kinds:
        mode = "historical_revision"
    else:
        mode = "append"
    reasons = {"asset_pool_population_proven_equivalent"}
    reasons.update(f"dependency_{item.role}_{item.change_kind}" for item in impacts)
    if requires_full_history and "historical_revision" in kinds:
        reasons.add("recursive_history_propagated_to_revision_end")
    if parent.coverage_end < revision_end:
        reasons.add("requested_coverage_extends_parent")
    return _partition_plan(
        factor_series_id=factor_series_id,
        target_asset_pool_revision_id=current_asset_pool_revision_id,
        target_dependencies=current_dependencies,
        parent=parent,
        parent_manifest=parent_manifest,
        mode=mode,
        revision_start=revision_start,
        revision_end=revision_end,
        affected_ranges=ranges,
        dependency_impacts=tuple(sorted(impacts, key=lambda item: item.role)),
        reason_codes=tuple(sorted(reasons)),
    )


def reusable_factor_partitions(
    manifest: FactorDatasetRevisionManifest | None,
    plan: FactorImpactPlan,
) -> tuple[FactorRevisionPartition, ...]:
    if manifest is None:
        return ()
    allowed = set(plan.reusable_partition_keys)
    return tuple(item for item in manifest.partitions if item.partition_key in allowed)


def write_factor_impact_plan(path: Path, plan: FactorImpactPlan) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = json.dumps(
        plan.serializable_document(),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    if path.exists():
        if path.read_text(encoding="utf-8") != document:
            raise ValueError("Factor impact plan identity collision")
        return
    temporary = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    temporary.write_text(document, encoding="utf-8")
    temporary.replace(path)


def _full_rebuild_plan(
    *,
    factor_series_id: uuid.UUID,
    target_asset_pool_revision_id: uuid.UUID,
    target_dependencies: tuple[FactorDependency, ...],
    requested_start: date,
    requested_end: date,
    reason_codes: tuple[str, ...],
    parent: FactorSeriesRevision | None = None,
) -> FactorImpactPlan:
    return FactorImpactPlan(
        factor_series_id=factor_series_id,
        parent_factor_series_revision_id=(
            parent.factor_series_revision_id if parent is not None else None
        ),
        target_asset_pool_revision_id=target_asset_pool_revision_id,
        target_dependencies=target_dependencies,
        mode="full_rebuild",
        revision_start=requested_start,
        revision_end=requested_end,
        computation_start=requested_start,
        computation_end=requested_end,
        affected_ranges=(ImpactRange(requested_start, requested_end),),
        reusable_partition_keys=(),
        affected_parent_partition_keys=(),
        dependency_impacts=(),
        reason_codes=tuple(sorted(set(reason_codes))),
    )


def _partition_plan(
    *,
    factor_series_id: uuid.UUID,
    target_asset_pool_revision_id: uuid.UUID,
    target_dependencies: tuple[FactorDependency, ...],
    parent: FactorSeriesRevision,
    parent_manifest: FactorDatasetRevisionManifest,
    mode: ImpactMode,
    revision_start: date,
    revision_end: date,
    affected_ranges: tuple[ImpactRange, ...],
    dependency_impacts: tuple[DependencyRevisionImpact, ...],
    reason_codes: tuple[str, ...],
) -> FactorImpactPlan:
    affected_partitions = tuple(
        item
        for item in parent_manifest.partitions
        if any(
            scope.intersects(item.coverage_start, item.coverage_end)
            for scope in affected_ranges
        )
    )
    affected_keys = tuple(sorted(item.partition_key for item in affected_partitions))
    reusable_keys = tuple(
        sorted(
            item.partition_key
            for item in parent_manifest.partitions
            if item.partition_key not in set(affected_keys)
            and item.coverage_start >= revision_start
            and item.coverage_end <= revision_end
        )
    )
    computation_start = min(
        (
            *(item.start for item in affected_ranges),
            *(item.coverage_start for item in affected_partitions),
        ),
        default=revision_start,
    )
    computation_end = max(
        (
            *(item.end for item in affected_ranges),
            *(item.coverage_end for item in affected_partitions),
        ),
        default=revision_end,
    )
    return FactorImpactPlan(
        factor_series_id=factor_series_id,
        parent_factor_series_revision_id=parent.factor_series_revision_id,
        target_asset_pool_revision_id=target_asset_pool_revision_id,
        target_dependencies=target_dependencies,
        mode=mode,
        revision_start=revision_start,
        revision_end=revision_end,
        computation_start=max(revision_start, computation_start),
        computation_end=min(revision_end, computation_end),
        affected_ranges=affected_ranges,
        reusable_partition_keys=reusable_keys,
        affected_parent_partition_keys=affected_keys,
        dependency_impacts=dependency_impacts,
        reason_codes=tuple(sorted(set(reason_codes))),
    )


def _dataset_edge_impact(
    parent: _DatasetRevisionState,
    child: _DatasetRevisionState,
) -> tuple[tuple[ImpactRange, ...], tuple[str, ...], bool]:
    left = {item.partition_key: item for item in parent.partitions}
    right = {item.partition_key: item for item in child.partitions}
    added = set(right) - set(left)
    removed = set(left) - set(right)
    changed = {
        key
        for key in set(left).intersection(right)
        if left[key].payload_hash != right[key].payload_hash
    }
    ranges = [ImpactRange(right[key].coverage_start, right[key].coverage_end) for key in added]
    ranges.extend(ImpactRange(left[key].coverage_start, left[key].coverage_end) for key in removed)
    ranges.extend(
        ImpactRange(
            min(left[key].coverage_start, right[key].coverage_start),
            max(left[key].coverage_end, right[key].coverage_end),
        )
        for key in changed
    )
    changed_keys = tuple(sorted(added | removed | changed))
    append_only = bool(added) and not removed and not changed and all(
        right[key].coverage_start > parent.coverage_end for key in added
    )
    return _merge_ranges(tuple(ranges)), changed_keys, append_only


def _advance_sessions(
    value: date,
    count: int,
    sessions: Sequence[date],
    *,
    ceiling: date,
) -> date:
    if count <= 0 or value >= ceiling:
        return min(value, ceiling)
    following = [item for item in sessions if value < item <= ceiling]
    if len(following) < count:
        return ceiling
    return following[count - 1]


def _open_extension_start(parent_end: date, revision_end: date) -> date:
    if parent_end.year < revision_end.year:
        return date(parent_end.year + 1, 1, 1)
    return date(parent_end.year, 1, 1)


def _clip_ranges(
    values: tuple[ImpactRange, ...],
    *,
    start: date,
    end: date,
) -> tuple[ImpactRange, ...]:
    return _merge_ranges(
        tuple(
            ImpactRange(max(start, item.start), min(end, item.end))
            for item in values
            if item.start <= end and item.end >= start
        )
    )


def _merge_ranges(values: tuple[ImpactRange, ...]) -> tuple[ImpactRange, ...]:
    if not values:
        return ()
    ordered = sorted(values)
    result: list[ImpactRange] = [ordered[0]]
    for item in ordered[1:]:
        previous = result[-1]
        if item.start <= previous.end:
            result[-1] = ImpactRange(previous.start, max(previous.end, item.end))
        else:
            result.append(item)
    return tuple(result)


__all__ = [
    "DependencyRevisionImpact",
    "FactorImpactPlan",
    "FactorImpactSource",
    "ImpactRange",
    "PostgresFactorImpactSource",
    "plan_factor_impact",
    "reusable_factor_partitions",
    "write_factor_impact_plan",
]
