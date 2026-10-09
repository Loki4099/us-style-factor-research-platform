"""Independent, immutable Factor Series identities for MigratoryBird v0.24."""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import Engine, and_, insert, select, update
from sqlalchemy.engine import RowMapping

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import (
    ExpressionNode,
    FactorDefinition,
    FactorRegistry,
    walk_expression,
)
from style_rotation.persistence.publication_lock import transaction_lock
from style_rotation.persistence.v024_schema import V024_METADATA

_SERIES = V024_METADATA.tables["data.factor_series"]
_REVISION = V024_METADATA.tables["data.factor_series_revision"]
_INPUT = V024_METADATA.tables["data.factor_series_revision_input"]
_HEAD = V024_METADATA.tables["data.factor_series_head"]


@dataclass(frozen=True, slots=True)
class FactorDependency:
    role: str
    dataset_revision_id: uuid.UUID
    revision_fingerprint: str

    def __post_init__(self) -> None:
        if not self.role:
            raise ValueError("Factor dependency role is empty")
        if len(self.revision_fingerprint) != 64:
            raise ValueError("Factor dependency fingerprint is not SHA-256")


@dataclass(frozen=True, slots=True)
class FactorSeriesIdentity:
    usage_profile: str
    universe_definition_id: uuid.UUID
    factor_definition_id: str
    factor_definition_semantic_fingerprint: str
    series_fingerprint: str
    factor_series_id: uuid.UUID

    @classmethod
    def build(
        cls,
        *,
        usage_profile: str,
        universe_definition_id: uuid.UUID,
        factor_definition_id: str,
        factor_definition_semantic_fingerprint: str,
    ) -> FactorSeriesIdentity:
        document = {
            "schema": "migratory_bird.factor_series_identity.v0.24",
            "usage_profile": usage_profile,
            "universe_definition_id": universe_definition_id,
            "factor_definition_id": factor_definition_id,
            "factor_definition_semantic_fingerprint": (factor_definition_semantic_fingerprint),
        }
        fingerprint = sha256_hexdigest(document)
        return cls(
            usage_profile=usage_profile,
            universe_definition_id=universe_definition_id,
            factor_definition_id=factor_definition_id,
            factor_definition_semantic_fingerprint=(factor_definition_semantic_fingerprint),
            series_fingerprint=fingerprint,
            factor_series_id=uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"MigratoryBird-v0.24:factor-series:{fingerprint}",
            ),
        )


@dataclass(frozen=True, slots=True)
class FactorSeriesRevision:
    factor_series_revision_id: uuid.UUID
    identity: FactorSeriesIdentity
    parent_factor_series_revision_id: uuid.UUID | None
    asset_pool_revision_id: uuid.UUID
    data_binding_set_id: uuid.UUID
    quality_gate_id: uuid.UUID
    factor_dataset_revision_id: uuid.UUID
    dependencies: tuple[FactorDependency, ...]
    coverage_start: date
    coverage_end: date
    partition_payload_hashes: tuple[str, ...]
    lineage_fingerprint: str
    validation_fingerprint: str
    revision_fingerprint: str
    manifest_path: Path

    @property
    def dependency_set_fingerprint(self) -> str:
        return dependency_set_fingerprint(self.dependencies)


class FactorSeriesRepository(Protocol):
    def find_compatible(
        self,
        *,
        identity: FactorSeriesIdentity,
        asset_pool_revision_id: uuid.UUID,
        data_binding_set_id: uuid.UUID,
        quality_gate_id: uuid.UUID,
        dependencies: tuple[FactorDependency, ...],
        required_start: date,
        required_end: date,
    ) -> FactorSeriesRevision | None: ...

    def find_parent(
        self,
        *,
        identity: FactorSeriesIdentity,
        asset_pool_revision_id: uuid.UUID,
        data_binding_set_id: uuid.UUID,
        quality_gate_id: uuid.UUID,
        dependencies: tuple[FactorDependency, ...],
        required_start: date,
        required_end: date,
    ) -> FactorSeriesRevision | None: ...

    def find_lineage_parent(
        self,
        *,
        identity: FactorSeriesIdentity,
        activation_channel: str,
        required_start: date,
        required_end: date,
    ) -> FactorSeriesRevision | None: ...

    def publish_and_activate(
        self,
        revision: FactorSeriesRevision,
        *,
        activation_channel: str,
    ) -> int: ...


class MemoryFactorSeriesRepository:
    """Small repository double used when no PostgreSQL engine was supplied."""

    def __init__(self) -> None:
        self._revisions: dict[uuid.UUID, FactorSeriesRevision] = {}
        self._heads: dict[tuple[str, str, str], tuple[uuid.UUID, int]] = {}

    def find_compatible(self, **kwargs: object) -> FactorSeriesRevision | None:
        candidates = self._matching(**kwargs)
        required_start = _date_arg(kwargs, "required_start")
        required_end = _date_arg(kwargs, "required_end")
        matches = [
            item
            for item in candidates
            if item.coverage_start <= required_start and item.coverage_end >= required_end
        ]
        return min(
            reversed(matches),
            key=lambda item: (
                (item.coverage_end - item.coverage_start).days,
                -item.coverage_start.toordinal(),
            ),
            default=None,
        )

    def find_parent(self, **kwargs: object) -> FactorSeriesRevision | None:
        candidates = self._matching(**kwargs)
        required_start = _date_arg(kwargs, "required_start")
        required_end = _date_arg(kwargs, "required_end")
        matches = [
            item
            for item in candidates
            if item.coverage_start <= required_start and item.coverage_end < required_end
        ]
        return max(matches, key=lambda item: item.coverage_end, default=None)

    def find_lineage_parent(
        self,
        *,
        identity: FactorSeriesIdentity,
        activation_channel: str,
        required_start: date,
        required_end: date,
    ) -> FactorSeriesRevision | None:
        head = self._heads.get(
            (identity.usage_profile, activation_channel, identity.factor_definition_id)
        )
        if head is None:
            return None
        revision = self._revisions[head[0]]
        if (
            revision.identity.factor_series_id != identity.factor_series_id
            or revision.coverage_start > required_start
            or revision.coverage_end > required_end
        ):
            return None
        return revision

    def _matching(self, **kwargs: object) -> list[FactorSeriesRevision]:
        identity = kwargs["identity"]
        if not isinstance(identity, FactorSeriesIdentity):
            raise TypeError("Factor Series identity is malformed")
        dependencies = kwargs["dependencies"]
        if not isinstance(dependencies, tuple):
            raise TypeError("Factor dependencies are malformed")
        dependency_fingerprint = dependency_set_fingerprint(dependencies)
        return [
            item
            for item in self._revisions.values()
            if item.identity.factor_series_id == identity.factor_series_id
            and item.asset_pool_revision_id == kwargs["asset_pool_revision_id"]
            and item.data_binding_set_id == kwargs["data_binding_set_id"]
            and item.quality_gate_id == kwargs["quality_gate_id"]
            and item.dependency_set_fingerprint == dependency_fingerprint
        ]

    def publish_and_activate(
        self,
        revision: FactorSeriesRevision,
        *,
        activation_channel: str,
    ) -> int:
        existing = self._revisions.get(revision.factor_series_revision_id)
        if existing is not None and existing != revision:
            raise ValueError("Factor Series revision identity collision")
        self._revisions[revision.factor_series_revision_id] = revision
        key = (
            revision.identity.usage_profile,
            activation_channel,
            revision.identity.factor_definition_id,
        )
        head = self._heads.get(key)
        if head is None:
            generation = 1
        elif head[0] == revision.factor_series_revision_id:
            generation = head[1]
        else:
            generation = head[1] + 1
        self._heads[key] = (revision.factor_series_revision_id, generation)
        return generation

    def head_revision_id(
        self,
        *,
        usage_profile: str,
        activation_channel: str,
        factor_definition_id: str,
    ) -> uuid.UUID | None:
        value = self._heads.get((usage_profile, activation_channel, factor_definition_id))
        return None if value is None else value[0]


class PostgresFactorSeriesRepository:
    """Indexed lookup plus atomic immutable-revision/head publication."""

    def __init__(self, engine: Engine, *, factor_root: Path) -> None:
        self._engine = engine
        self._factor_root = factor_root.resolve()

    def find_compatible(self, **kwargs: object) -> FactorSeriesRevision | None:
        return self._find(compatible=True, **kwargs)

    def find_parent(self, **kwargs: object) -> FactorSeriesRevision | None:
        return self._find(compatible=False, **kwargs)

    def find_lineage_parent(
        self,
        *,
        identity: FactorSeriesIdentity,
        activation_channel: str,
        required_start: date,
        required_end: date,
    ) -> FactorSeriesRevision | None:
        statement = (
            select(_REVISION)
            .join(_HEAD, _HEAD.c.factor_series_revision_id == _REVISION.c.factor_series_revision_id)
            .where(
                _HEAD.c.usage_profile == identity.usage_profile,
                _HEAD.c.activation_channel == activation_channel,
                _HEAD.c.factor_definition_id == identity.factor_definition_id,
                _REVISION.c.factor_series_id == identity.factor_series_id,
                _REVISION.c.coverage_start <= required_start,
                _REVISION.c.coverage_end <= required_end,
            )
            .limit(1)
        )
        with self._engine.connect() as connection:
            row = connection.execute(statement).mappings().one_or_none()
        if row is None:
            return None
        return self._available_revision(self._revision_from_row(row, identity=identity))

    def _find(self, *, compatible: bool, **kwargs: object) -> FactorSeriesRevision | None:
        identity = kwargs["identity"]
        dependencies = kwargs["dependencies"]
        if not isinstance(identity, FactorSeriesIdentity) or not isinstance(dependencies, tuple):
            raise TypeError("Factor Series lookup is malformed")
        required_start = _date_arg(kwargs, "required_start")
        required_end = _date_arg(kwargs, "required_end")
        predicates = (
            _REVISION.c.factor_series_id == identity.factor_series_id,
            _REVISION.c.asset_pool_revision_id == kwargs["asset_pool_revision_id"],
            _REVISION.c.data_binding_set_id == kwargs["data_binding_set_id"],
            _REVISION.c.quality_gate_id == kwargs["quality_gate_id"],
            _REVISION.c.dependency_set_fingerprint == dependency_set_fingerprint(dependencies),
            _REVISION.c.coverage_start <= required_start,
        )
        if compatible:
            statement = (
                select(_REVISION)
                .where(*predicates, _REVISION.c.coverage_end >= required_end)
                .order_by(
                    _REVISION.c.coverage_end.asc(),
                    _REVISION.c.coverage_start.desc(),
                    _REVISION.c.published_at.desc(),
                )
                .limit(1)
            )
        else:
            statement = (
                select(_REVISION)
                .where(*predicates, _REVISION.c.coverage_end < required_end)
                .order_by(_REVISION.c.coverage_end.desc())
                .limit(1)
            )
        with self._engine.connect() as connection:
            row = connection.execute(statement).mappings().one_or_none()
        if row is None:
            return None
        return self._available_revision(
            self._revision_from_row(row, identity=identity, expected_dependencies=dependencies)
        )

    @staticmethod
    def _available_revision(revision: FactorSeriesRevision) -> FactorSeriesRevision | None:
        # SQL snapshots may outlive their disposable physical cache. Missing files
        # require a normal cold materialization; readable corrupt files still fail
        # the materializer's checksum/schema checks, and permission errors propagate.
        try:
            with revision.manifest_path.open("rb") as stream:
                stream.read(1)
        except FileNotFoundError:
            return None
        return revision

    def _revision_from_row(
        self,
        row: RowMapping,
        *,
        identity: FactorSeriesIdentity,
        expected_dependencies: tuple[FactorDependency, ...] | None = None,
    ) -> FactorSeriesRevision:
        with self._engine.connect() as connection:
            input_rows = (
                connection.execute(
                    select(_INPUT)
                    .where(_INPUT.c.factor_series_revision_id == row["factor_series_revision_id"])
                    .order_by(_INPUT.c.ordinal)
                )
                .mappings()
                .all()
            )
        observed_dependencies = tuple(
            FactorDependency(
                role=item["dependency_role"],
                dataset_revision_id=item["dataset_revision_id"],
                revision_fingerprint=item["revision_fingerprint"],
            )
            for item in input_rows
        )
        if expected_dependencies is not None and observed_dependencies != expected_dependencies:
            raise ValueError("Factor Series dependency fingerprint collision")
        manifest_path = (self._factor_root / row["manifest_uri"]).resolve()
        if not manifest_path.is_relative_to(self._factor_root):
            raise ValueError("Factor Series manifest escaped Factor root")
        return FactorSeriesRevision(
            factor_series_revision_id=row["factor_series_revision_id"],
            identity=identity,
            parent_factor_series_revision_id=row["parent_factor_series_revision_id"],
            asset_pool_revision_id=row["asset_pool_revision_id"],
            data_binding_set_id=row["data_binding_set_id"],
            quality_gate_id=row["quality_gate_id"],
            factor_dataset_revision_id=row["factor_dataset_revision_id"],
            dependencies=observed_dependencies,
            coverage_start=row["coverage_start"],
            coverage_end=row["coverage_end"],
            partition_payload_hashes=tuple(row["partition_payload_hashes"]),
            lineage_fingerprint=row["lineage_fingerprint"],
            validation_fingerprint=row["validation_fingerprint"],
            revision_fingerprint=row["revision_fingerprint"],
            manifest_path=manifest_path,
        )

    def publish_and_activate(
        self,
        revision: FactorSeriesRevision,
        *,
        activation_channel: str,
    ) -> int:
        now = datetime.now(UTC)
        manifest_uri = revision.manifest_path.resolve().relative_to(self._factor_root).as_posix()
        with self._engine.begin() as connection:
            transaction_lock(connection, "factor-series:" + str(revision.identity.factor_series_id))
            transaction_lock(
                connection,
                "factor-head:"
                + str(
                    (
                        revision.identity.usage_profile,
                        activation_channel,
                        revision.identity.factor_definition_id,
                    )
                ),
            )
            existing_series = connection.scalar(
                select(_SERIES.c.factor_series_id).where(
                    _SERIES.c.factor_series_id == revision.identity.factor_series_id
                )
            )
            if existing_series is None:
                connection.execute(
                    insert(_SERIES).values(
                        factor_series_id=revision.identity.factor_series_id,
                        usage_profile=revision.identity.usage_profile,
                        universe_definition_id=revision.identity.universe_definition_id,
                        factor_definition_id=revision.identity.factor_definition_id,
                        factor_definition_semantic_fingerprint=(
                            revision.identity.factor_definition_semantic_fingerprint
                        ),
                        series_fingerprint=revision.identity.series_fingerprint,
                    )
                )
            existing_revision = (
                connection.execute(
                    select(_REVISION).where(
                        _REVISION.c.factor_series_revision_id == revision.factor_series_revision_id
                    )
                )
                .mappings()
                .one_or_none()
            )
            if existing_revision is not None:
                expected = dict(
                    factor_series_id=revision.identity.factor_series_id,
                    factor_dataset_revision_id=revision.factor_dataset_revision_id,
                    dependency_set_fingerprint=revision.dependency_set_fingerprint,
                    revision_fingerprint=revision.revision_fingerprint,
                    coverage_start=revision.coverage_start,
                    coverage_end=revision.coverage_end,
                    manifest_uri=manifest_uri,
                )
                if any(existing_revision[k] != v for k, v in expected.items()):
                    raise ValueError("factor_series_revision_identity_collision")
            if existing_revision is None:
                connection.execute(
                    insert(_REVISION).values(
                        factor_series_revision_id=revision.factor_series_revision_id,
                        factor_series_id=revision.identity.factor_series_id,
                        parent_factor_series_revision_id=(
                            revision.parent_factor_series_revision_id
                        ),
                        asset_pool_revision_id=revision.asset_pool_revision_id,
                        data_binding_set_id=revision.data_binding_set_id,
                        quality_gate_id=revision.quality_gate_id,
                        factor_dataset_revision_id=revision.factor_dataset_revision_id,
                        dependency_set_fingerprint=revision.dependency_set_fingerprint,
                        coverage_start=revision.coverage_start,
                        coverage_end=revision.coverage_end,
                        partition_payload_hashes=list(revision.partition_payload_hashes),
                        lineage_fingerprint=revision.lineage_fingerprint,
                        validation_fingerprint=revision.validation_fingerprint,
                        revision_fingerprint=revision.revision_fingerprint,
                        manifest_uri=manifest_uri,
                        published_at=now,
                    )
                )
                connection.execute(
                    insert(_INPUT),
                    [
                        {
                            "factor_series_revision_id": revision.factor_series_revision_id,
                            "dataset_revision_id": item.dataset_revision_id,
                            "dependency_role": item.role,
                            "revision_fingerprint": item.revision_fingerprint,
                            "ordinal": ordinal,
                        }
                        for ordinal, item in enumerate(revision.dependencies)
                    ],
                )
            head_key = and_(
                _HEAD.c.usage_profile == revision.identity.usage_profile,
                _HEAD.c.activation_channel == activation_channel,
                _HEAD.c.factor_definition_id == revision.identity.factor_definition_id,
            )
            head = (
                connection.execute(select(_HEAD).where(head_key).with_for_update())
                .mappings()
                .one_or_none()
            )
            if head is None:
                generation = 1
                connection.execute(
                    insert(_HEAD).values(
                        usage_profile=revision.identity.usage_profile,
                        activation_channel=activation_channel,
                        factor_definition_id=revision.identity.factor_definition_id,
                        factor_series_revision_id=revision.factor_series_revision_id,
                        generation=generation,
                        activated_at=now,
                    )
                )
            elif head["factor_series_revision_id"] == revision.factor_series_revision_id:
                generation = int(head["generation"])
            else:
                generation = int(head["generation"]) + 1
                changed = connection.execute(
                    update(_HEAD)
                    .where(head_key, _HEAD.c.generation == head["generation"])
                    .values(
                        factor_series_revision_id=revision.factor_series_revision_id,
                        generation=generation,
                        activated_at=now,
                    )
                )
                if changed.rowcount != 1:
                    raise RuntimeError("v024_factor_head_compare_and_swap_conflict")
            return generation


def factor_definition_semantic_fingerprint(
    registry: FactorRegistry,
    definition: FactorDefinition,
) -> str:
    roots = (definition.raw_expression,) + (
        (definition.score_transform,) if definition.score_transform is not None else ()
    )
    reached_nodes = tuple(node for root in roots for node in walk_expression(root))
    reached_derived = tuple(
        item for item in registry.input_contract.derived_inputs if item.expression in reached_nodes
    )
    reached_operators = {node.op for node in reached_nodes}
    for item in reached_derived:
        reached_operators.update(node.op for node in walk_expression(item.expression))
    operator_by_key = {item.operator_key: item for item in registry.operator_registry}
    document = {
        "schema": "migratory_bird.factor_definition_semantics.v0.24",
        "definition_id": definition.definition_id,
        "namespace": definition.namespace,
        "family_key": definition.family_key,
        "entity_axis": definition.entity_axis,
        "applicable_asset_types": definition.applicable_asset_types,
        "stored_terminal": definition.stored_terminal,
        "direction": definition.direction,
        "numeric_contract": definition.numeric_contract,
        "known_at": definition.known_at,
        "history": definition.history.model_dump(mode="json"),
        "raw_expression": definition.raw_expression.model_dump(mode="json"),
        "score_transform": (
            definition.score_transform.model_dump(mode="json")
            if definition.score_transform is not None
            else None
        ),
        "reached_derived_inputs": tuple(
            item.model_dump(mode="json")
            for item in sorted(reached_derived, key=lambda item: item.derived_key)
        ),
        "operator_semantics": tuple(
            operator_by_key[key].model_dump(mode="json") for key in sorted(reached_operators)
        ),
    }
    return sha256_hexdigest(document)


def factor_dependency_roles(
    registry: FactorRegistry,
    definition: FactorDefinition,
) -> tuple[str, ...]:
    field_keys = _expanded_input_keys(registry, definition)
    bindings_by_key = {item.input_key: item for item in registry.input_contract.input_bindings}
    roles = {"calendar"}
    for key in field_keys:
        binding = bindings_by_key.get(key)
        if binding is None:
            raise ValueError(f"Factor definition has unbound dependency field: {key}")
        roles.add(binding.dataset_role)
    return tuple(sorted(roles))


def _expanded_input_keys(
    registry: FactorRegistry,
    definition: FactorDefinition,
) -> set[str]:
    derived = {item.derived_key: item for item in registry.input_contract.derived_inputs}
    discovered = _field_keys(definition.raw_expression)
    pending = list(discovered & set(derived))
    while pending:
        key = pending.pop()
        reached = _field_keys(derived[key].expression)
        fresh = reached - discovered
        discovered.update(fresh)
        pending.extend(fresh & set(derived))
    return discovered - set(derived)


def canonical_dependencies(
    registry: FactorRegistry,
    definition: FactorDefinition,
    *,
    bindings_by_role: Mapping[str, Any],
    valuation_sources: tuple[tuple[uuid.UUID, str], ...] = (),
) -> tuple[FactorDependency, ...]:
    result: list[FactorDependency] = []
    for role in factor_dependency_roles(registry, definition):
        if role == "valuation_market" and valuation_sources:
            result.extend(
                FactorDependency(
                    role=f"valuation_market:{rid}",
                    dataset_revision_id=rid,
                    revision_fingerprint=fingerprint,
                )
                for rid, fingerprint in valuation_sources
            )
            continue
        try:
            binding = bindings_by_role[role]
            dataset_revision_id = binding.dataset_revision_id
            revision_fingerprint = binding.revision_fingerprint
        except (KeyError, AttributeError) as error:
            raise ValueError(f"factor_input_role_not_bound:{role}") from error
        result.append(
            FactorDependency(
                role=role,
                dataset_revision_id=dataset_revision_id,
                revision_fingerprint=revision_fingerprint,
            )
        )
    return tuple(sorted(result, key=lambda item: item.role))


def dependency_set_fingerprint(dependencies: tuple[FactorDependency, ...]) -> str:
    if dependencies != tuple(sorted(dependencies, key=lambda item: item.role)):
        raise ValueError("Factor dependencies are not canonical")
    return sha256_hexdigest(
        {
            "schema": "migratory_bird.factor_dependency_set.v0.24",
            "dependencies": tuple(
                (item.role, item.dataset_revision_id, item.revision_fingerprint)
                for item in dependencies
            ),
        }
    )


def build_factor_series_revision(
    *,
    identity: FactorSeriesIdentity,
    parent: FactorSeriesRevision | None,
    asset_pool_revision_id: uuid.UUID,
    data_binding_set_id: uuid.UUID,
    quality_gate_id: uuid.UUID,
    factor_dataset_revision_id: uuid.UUID,
    dependencies: tuple[FactorDependency, ...],
    coverage_start: date,
    coverage_end: date,
    partition_payload_hashes: tuple[str, ...],
    manifest_path: Path,
) -> FactorSeriesRevision:
    if partition_payload_hashes != tuple(sorted(set(partition_payload_hashes))):
        raise ValueError("Factor partition hashes are not canonical")
    lineage_document = {
        "factor_series_id": identity.factor_series_id,
        "asset_pool_revision_id": asset_pool_revision_id,
        "data_binding_set_id": data_binding_set_id,
        "quality_gate_id": quality_gate_id,
        "dependencies": tuple(
            (item.role, item.dataset_revision_id, item.revision_fingerprint)
            for item in dependencies
        ),
    }
    lineage_fingerprint = sha256_hexdigest(lineage_document)
    validation_fingerprint = sha256_hexdigest(
        {
            "schema": "migratory_bird.factor_series_validation.v0.24",
            "row_contract": ("factor_value_daily_or_factor_context_value_daily_xor_missing_reason"),
            "factor_dataset_revision_id": factor_dataset_revision_id,
            "quality_gate_id": quality_gate_id,
            "partition_payload_hashes": partition_payload_hashes,
        }
    )
    revision_document = {
        "schema": "migratory_bird.factor_series_revision.v0.24",
        "factor_series_id": identity.factor_series_id,
        "parent_factor_series_revision_id": (
            parent.factor_series_revision_id if parent is not None else None
        ),
        "asset_pool_revision_id": asset_pool_revision_id,
        "data_binding_set_id": data_binding_set_id,
        "quality_gate_id": quality_gate_id,
        "exact_dependency_dataset_revision_ids": tuple(
            sorted({item.dataset_revision_id for item in dependencies}, key=str)
        ),
        "coverage_start": coverage_start,
        "coverage_end": coverage_end,
        "partition_payload_hashes": partition_payload_hashes,
        "lineage_fingerprint": lineage_fingerprint,
    }
    revision_fingerprint = sha256_hexdigest(revision_document)
    return FactorSeriesRevision(
        factor_series_revision_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:factor-series-revision:{revision_fingerprint}",
        ),
        identity=identity,
        parent_factor_series_revision_id=(
            parent.factor_series_revision_id if parent is not None else None
        ),
        asset_pool_revision_id=asset_pool_revision_id,
        data_binding_set_id=data_binding_set_id,
        quality_gate_id=quality_gate_id,
        factor_dataset_revision_id=factor_dataset_revision_id,
        dependencies=dependencies,
        coverage_start=coverage_start,
        coverage_end=coverage_end,
        partition_payload_hashes=partition_payload_hashes,
        lineage_fingerprint=lineage_fingerprint,
        validation_fingerprint=validation_fingerprint,
        revision_fingerprint=revision_fingerprint,
        manifest_path=manifest_path,
    )


def _field_keys(node: ExpressionNode) -> set[str]:
    result: set[str] = set()
    for item in walk_expression(node):
        if item.op == "Field":
            value = item.params.get("field_key")
            if isinstance(value, str) and value != "raw_factor_value":
                result.add(value)
    return result


def _date_arg(kwargs: dict[str, object], key: str) -> date:
    value = kwargs[key]
    if not isinstance(value, date):
        raise TypeError(f"Factor Series {key} is malformed")
    return value


__all__ = [
    "FactorDependency",
    "FactorSeriesIdentity",
    "FactorSeriesRepository",
    "FactorSeriesRevision",
    "MemoryFactorSeriesRepository",
    "PostgresFactorSeriesRepository",
    "build_factor_series_revision",
    "canonical_dependencies",
    "dependency_set_fingerprint",
    "factor_definition_semantic_fingerprint",
    "factor_dependency_roles",
]
