from __future__ import annotations

import hashlib
import io
import json
import re
import uuid
from collections import defaultdict
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection, RowMapping

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.lineage.service import ArtifactService, DependencyInput
from style_rotation.v022.aggregation_runtime import (
    AggregationDimension,
    WeightedAggregationInput,
    execute_deterministic_aggregation,
)
from style_rotation.v022.dag import ClaimedGraphWork
from style_rotation.v022.model_compat_runtime import (
    AggregationSignalPoint,
    LegacyModelCompatibilityRuntime,
)
from style_rotation.v022.model_migration import load_model_migration_registry
from style_rotation.v022.payload_runtime import LocalPayloadObjectStore
from style_rotation.v022.runtime_contract import (
    V022RuntimeContractError,
    V022RuntimeDataError,
)

FINAL_SIGNAL_CONTRACT_KEY = "final_signal_numeric"
FINAL_SIGNAL_CONTRACT_VERSION = 1
FINAL_SIGNAL_OUTPUT_PORT = "final_signal_numeric"
CANONICAL_ENCODING_KEY = "canonical_parquet"
CANONICAL_ENCODING_VERSION = 1
OUTPUT_ARTIFACT_TYPE = "v022_payload_manifest"
AGGREGATION_RUN_ARTIFACT_TYPE = "v022_aggregation_run"
OUTPUT_COLUMNS = (
    "decision_date",
    "asset_id",
    "signal_value",
    "known_at",
    "input_revision",
    "missing_reason",
)
_OBJECT_URI = re.compile(
    r"payload-object://sha256/([0-9a-f]{64})\.([a-z0-9][a-z0-9._-]{0,19})"
)


@dataclass(frozen=True, slots=True)
class SignalManifestPoint:
    asset_id: uuid.UUID
    asset_key: str
    decision_date: date
    signal_value: Decimal | None
    known_at: datetime
    input_revision: str
    missing_reason: str | None


@dataclass(frozen=True, slots=True)
class VerifiedAggregationInput:
    compiled_feature_occurrence_id: uuid.UUID
    feature_variant_key: str
    slot_key: str
    ordinal: int
    payload_manifest_id: uuid.UUID
    manifest_artifact_id: uuid.UUID
    manifest_hash: str
    points: tuple[SignalManifestPoint, ...]


@dataclass(frozen=True, slots=True)
class AggregationOutputPoint:
    asset_id: uuid.UUID
    asset_key: str
    decision_date: date
    signal_value: Decimal | None
    known_at: datetime
    input_revision: str
    missing_reason: str | None


@dataclass(frozen=True, slots=True)
class AggregationCalculation:
    family_key: str
    parameter_preset_key: str | None
    points: tuple[AggregationOutputPoint, ...]
    calculation_fingerprint: str


@dataclass(frozen=True, slots=True)
class PublishedAggregationOutput:
    aggregation_run_id: uuid.UUID
    graph_work_item_id: uuid.UUID
    artifact_id: uuid.UUID
    payload_manifest_id: uuid.UUID
    payload_partition_id: uuid.UUID
    manifest_hash: str
    calculation_fingerprint: str
    reused_publication: bool


@dataclass(frozen=True, slots=True)
class _AggregationInputBinding:
    compiled_feature_occurrence_id: uuid.UUID
    feature_variant_key: str
    slot_key: str
    ordinal: int
    payload_manifest_id: uuid.UUID
    manifest_artifact_id: uuid.UUID
    manifest_hash: str


@dataclass(frozen=True, slots=True)
class _AggregationWorkContext:
    graph_run_id: uuid.UUID
    graph_work_item_id: uuid.UUID
    fencing_token: int
    worker_key: str
    execution_fingerprint: str
    catalog_release_id: uuid.UUID
    aggregation_run_id: uuid.UUID
    aggregation_run_artifact_id: uuid.UUID
    aggregation_version_id: uuid.UUID
    aggregation_version_artifact_id: uuid.UUID
    output_payload_contract_version_id: uuid.UUID
    physical_encoding_version_id: uuid.UUID
    family_key: str
    parameter_preset_key: str | None
    resolved_parameters: Mapping[str, object]
    requested_range: Mapping[str, object]
    executor_version: str
    environment_fingerprint: str
    asset_keys: Mapping[uuid.UUID, str]
    inputs: tuple[_AggregationInputBinding, ...]


@dataclass(frozen=True, slots=True)
class _PreparedAggregationOutput:
    content: bytes
    content_hash: str
    storage_uri: str
    byte_size: int
    row_count: int
    missing_count: int
    coverage_document: Mapping[str, object]
    partition_key: Mapping[str, object]
    payload_object_id: uuid.UUID
    payload_partition_id: uuid.UUID
    partition_descriptor_hash: str
    payload_manifest_id: uuid.UUID
    logical_payload_fingerprint: str
    manifest_hash: str


class FrozenAggregationRecipeResolver:
    """Resolve only an explicitly frozen v0.21-to-v0.22 recipe.

    Hierarchical and directional Aggregations cannot infer dimensions or weights
    from selected inputs.  The frozen registry must identify exactly one recipe by
    Family, Parameter Preset, and the complete selected Feature Variant set.
    """

    def __init__(self, registry: Mapping[str, Any]) -> None:
        self.registry = registry
        self.runtime = LegacyModelCompatibilityRuntime(registry)

    @classmethod
    def from_path(cls, path: Path) -> FrozenAggregationRecipeResolver:
        return cls(load_model_migration_registry(path))

    def resolve(
        self,
        family_key: str,
        parameter_preset_key: str | None,
        feature_variant_keys: Sequence[str],
    ) -> Mapping[str, Any]:
        if len(feature_variant_keys) != len(set(feature_variant_keys)):
            raise V022RuntimeContractError(
                "aggregation_duplicate_feature_variant",
                "Aggregation inputs must have unique Feature Variant identities",
            )
        selected = frozenset(feature_variant_keys)
        matches = []
        for record in self.registry["records"]:
            mapping = record["mapping"]
            if (
                mapping["family_key"] == family_key
                and mapping.get("parameter_preset_key") == parameter_preset_key
                and frozenset(mapping["input_signal_variant_keys"]) == selected
                and len(mapping["input_signal_variant_keys"]) == len(selected)
            ):
                matches.append(record)
        if len(matches) != 1:
            raise V022RuntimeContractError(
                "aggregation_frozen_recipe_not_unique",
                "Hierarchical Aggregation requires exactly one frozen recipe",
                details={
                    "family_key": family_key,
                    "parameter_preset_key": parameter_preset_key,
                    "feature_variant_keys": sorted(selected),
                    "match_count": len(matches),
                },
            )
        return cast(Mapping[str, Any], matches[0])


class VerifiedSignalManifestReader:
    """Read a published, verified, materialized final-signal Manifest.

    The database is authoritative for object state and Artifact identity.  A raw
    URI supplied by a caller is never accepted.
    """

    def __init__(self, engine: Engine, object_root: Path) -> None:
        self._engine = engine
        self._object_root = object_root.resolve()

    def read(
        self,
        *,
        payload_manifest_id: uuid.UUID,
        expected_manifest_hash: str,
        expected_artifact_id: uuid.UUID,
        catalog_release_id: uuid.UUID,
        allowed_asset_keys: Mapping[uuid.UUID, str],
    ) -> tuple[SignalManifestPoint, ...]:
        with self._engine.connect() as connection:
            header = _manifest_header(connection, payload_manifest_id)
            partitions = _manifest_partitions(connection, payload_manifest_id)
            contents = tuple(self._read_verified_object(row) for row in partitions)
            asset_ids = {
                asset_id
                for row, content in zip(partitions, contents, strict=True)
                for asset_id in _parquet_asset_ids(
                    content, row["file_extension"]
                )
            }
            _validate_manifest_catalog_membership(
                connection,
                catalog_release_id=catalog_release_id,
                header=header,
            )
            validate_exact_asset_context(asset_ids, allowed_asset_keys)

        _validate_manifest_header(
            header,
            expected_manifest_hash=expected_manifest_hash,
            expected_artifact_id=expected_artifact_id,
            partition_count=len(partitions),
        )
        points: list[SignalManifestPoint] = []
        byte_size = 0
        row_count = 0
        for ordinal, (row, content) in enumerate(
            zip(partitions, contents, strict=True)
        ):
            if row["ordinal"] != ordinal:
                raise V022RuntimeDataError(
                    "aggregation_manifest_partition_ordinal_gap",
                    "Payload Manifest partitions require contiguous canonical ordinals",
                )
            partition_points = parse_final_signal_numeric_parquet(
                content, allowed_asset_keys
            )
            _validate_partition_coverage(row, partition_points)
            points.extend(partition_points)
            byte_size += len(content)
            row_count += len(partition_points)
        if byte_size != header["byte_size"] or row_count != header["row_or_item_count"]:
            raise V022RuntimeDataError(
                "aggregation_manifest_totals_mismatch",
                "Payload Manifest byte or row totals differ from verified partitions",
            )
        ordered = tuple(points)
        _validate_canonical_point_order(ordered)
        _validate_manifest_coverage(header["coverage_document"], ordered)
        return ordered

    def _read_verified_object(self, row: RowMapping) -> bytes:
        if (
            row["object_state"] != "published"
            or row["verification_status"] != "verified"
            or row["verified_at"] is None
        ):
            raise V022RuntimeDataError(
                "aggregation_payload_object_unverified",
                "Aggregation input Object must be published and independently verified",
            )
        match = _OBJECT_URI.fullmatch(str(row["storage_uri"]))
        if match is None or match.group(1) != row["object_content_hash"]:
            raise V022RuntimeDataError(
                "aggregation_payload_object_uri_invalid",
                "Payload Object URI is not its exact content-addressed identity",
            )
        if match.group(2) != row["file_extension"]:
            raise V022RuntimeDataError(
                "aggregation_payload_encoding_mismatch",
                "Payload Object extension differs from the frozen encoding",
            )
        object_directory = (self._object_root / "sha256").resolve()
        path = (object_directory / f"{match.group(1)}.{match.group(2)}").resolve()
        if path.parent != object_directory:
            raise V022RuntimeDataError(
                "aggregation_payload_object_path_escape",
                "Payload Object URI escapes the configured object root",
            )
        try:
            content = path.read_bytes()
        except OSError as error:
            raise V022RuntimeDataError(
                "aggregation_payload_object_unreadable",
                "Verified Payload Object bytes are unavailable",
            ) from error
        if (
            hashlib.sha256(content).hexdigest() != row["object_content_hash"]
            or len(content) != row["object_byte_size"]
            or len(content) != row["partition_byte_size"]
        ):
            raise V022RuntimeDataError(
                "aggregation_payload_object_hash_mismatch",
                "Payload Object bytes differ from their verified database identity",
            )
        return content


class AggregationWorkExecutor:
    """Materialize one already-planned deterministic Aggregation GraphWork item."""

    def __init__(
        self,
        engine: Engine,
        *,
        object_store: LocalPayloadObjectStore,
        object_root: Path,
        model_registry_path: Path | None = None,
    ) -> None:
        self._engine = engine
        self._object_store = object_store
        self._reader = VerifiedSignalManifestReader(engine, object_root)
        self._recipe_resolver = (
            FrozenAggregationRecipeResolver.from_path(model_registry_path)
            if model_registry_path is not None
            else None
        )

    def execute(
        self,
        *,
        graph_run_id: uuid.UUID,
        claim: ClaimedGraphWork,
        worker_key: str,
    ) -> PublishedAggregationOutput:
        if claim.work_kind != "aggregation":
            raise V022RuntimeContractError(
                "aggregation_work_kind_mismatch",
                "Aggregation executor accepts only Aggregation GraphWork",
            )
        context = _load_work_context(
            self._engine,
            graph_run_id=graph_run_id,
            claim=claim,
            worker_key=worker_key,
        )
        verified_inputs = tuple(
            VerifiedAggregationInput(
                compiled_feature_occurrence_id=item.compiled_feature_occurrence_id,
                feature_variant_key=item.feature_variant_key,
                slot_key=item.slot_key,
                ordinal=item.ordinal,
                payload_manifest_id=item.payload_manifest_id,
                manifest_artifact_id=item.manifest_artifact_id,
                manifest_hash=item.manifest_hash,
                points=self._reader.read(
                    payload_manifest_id=item.payload_manifest_id,
                    expected_manifest_hash=item.manifest_hash,
                    expected_artifact_id=item.manifest_artifact_id,
                    catalog_release_id=context.catalog_release_id,
                    allowed_asset_keys=context.asset_keys,
                ),
            )
            for item in context.inputs
        )
        calculation = execute_verified_aggregation(
            family_key=context.family_key,
            parameter_preset_key=context.parameter_preset_key,
            inputs=verified_inputs,
            recipe_resolver=self._recipe_resolver,
        )
        content = encode_final_signal_numeric_parquet(calculation.points)
        prepared = _prepare_aggregation_output(
            self._object_store,
            context=context,
            calculation=calculation,
            content=content,
        )
        return _publish_aggregation_output(
            self._engine,
            context=context,
            calculation=calculation,
            prepared=prepared,
        )


def parse_final_signal_numeric_parquet(
    content: bytes,
    asset_keys: Mapping[uuid.UUID, str],
) -> tuple[SignalManifestPoint, ...]:
    try:
        table = pq.read_table(io.BytesIO(content))
    except Exception as error:
        raise V022RuntimeDataError(
            "aggregation_payload_not_parquet",
            "Aggregation input is not readable canonical Parquet",
        ) from error
    if tuple(table.column_names) != OUTPUT_COLUMNS:
        raise V022RuntimeContractError(
            "aggregation_payload_schema_mismatch",
            "final_signal_numeric requires its exact canonical column order",
            details={"actual_columns": table.column_names},
        )
    if not table.schema.equals(_final_signal_arrow_schema(), check_metadata=False):
        raise V022RuntimeContractError(
            "aggregation_payload_schema_mismatch",
            "final_signal_numeric requires date32/UUID-string/Decimal-Q18/UTC-us fields",
            details={"actual_schema": str(table.schema)},
        )
    rows = table.to_pylist()
    points: list[SignalManifestPoint] = []
    for row in rows:
        try:
            asset_id = uuid.UUID(str(row["asset_id"]))
        except (TypeError, ValueError) as error:
            raise V022RuntimeDataError(
                "aggregation_asset_identity_invalid",
                "final_signal_numeric contains an invalid Asset identity",
            ) from error
        asset_key = asset_keys.get(asset_id)
        if asset_key is None:
            raise V022RuntimeDataError(
                "aggregation_asset_identity_unfrozen",
                "final_signal_numeric Asset is absent from the frozen Registry",
                details={"asset_id": str(asset_id)},
            )
        decision_date = row["decision_date"]
        if not isinstance(decision_date, date) or isinstance(decision_date, datetime):
            raise V022RuntimeDataError(
                "aggregation_decision_date_invalid",
                "final_signal_numeric decision_date must be a date",
            )
        signal_value = row["signal_value"]
        if signal_value is not None and (
            not isinstance(signal_value, Decimal) or not signal_value.is_finite()
        ):
            raise V022RuntimeDataError(
                "aggregation_signal_value_invalid",
                "final_signal_numeric value must be a finite canonical Decimal or missing",
            )
        known_at = row["known_at"]
        if not isinstance(known_at, datetime) or known_at.utcoffset() is None:
            raise V022RuntimeDataError(
                "aggregation_known_at_invalid",
                "final_signal_numeric known_at must be timezone-aware",
            )
        revision = row["input_revision"]
        if not isinstance(revision, str) or not revision.strip():
            raise V022RuntimeDataError(
                "aggregation_input_revision_invalid",
                "final_signal_numeric input_revision must be nonblank",
            )
        missing_reason = row["missing_reason"]
        if signal_value is None:
            if not isinstance(missing_reason, str) or not missing_reason.strip():
                raise V022RuntimeDataError(
                    "aggregation_missing_reason_required",
                    "A missing signal value requires an explicit missing_reason",
                )
        elif missing_reason is not None:
            raise V022RuntimeDataError(
                "aggregation_unexpected_missing_reason",
                "A present signal value cannot carry a missing_reason",
            )
        points.append(
            SignalManifestPoint(
                asset_id=asset_id,
                asset_key=asset_key,
                decision_date=decision_date,
                signal_value=signal_value,
                known_at=known_at.astimezone(UTC),
                input_revision=revision,
                missing_reason=missing_reason,
            )
        )
    ordered = tuple(points)
    _validate_canonical_point_order(ordered)
    return ordered


def validate_exact_asset_context(
    asset_ids: set[uuid.UUID],
    allowed_asset_keys: Mapping[uuid.UUID, str],
) -> None:
    if not asset_ids or asset_ids != set(allowed_asset_keys):
        raise V022RuntimeDataError(
            "aggregation_asset_context_mismatch",
            "Aggregation input does not reproduce the exact frozen Asset Context",
            details={
                "expected_asset_count": len(allowed_asset_keys),
                "actual_asset_count": len(asset_ids),
            },
        )


def execute_verified_aggregation(
    *,
    family_key: str,
    parameter_preset_key: str | None,
    inputs: tuple[VerifiedAggregationInput, ...],
    recipe_resolver: FrozenAggregationRecipeResolver | None = None,
) -> AggregationCalculation:
    if not inputs:
        raise V022RuntimeContractError(
            "aggregation_inputs_empty",
            "Deterministic Aggregation requires at least one published input Manifest",
        )
    if tuple(item.ordinal for item in inputs) != tuple(range(len(inputs))):
        raise V022RuntimeContractError(
            "aggregation_input_ordinal_gap",
            "Aggregation inputs require contiguous compiled ordinals",
        )
    if len({item.compiled_feature_occurrence_id for item in inputs}) != len(inputs):
        raise V022RuntimeContractError(
            "aggregation_input_occurrence_duplicate",
            "Aggregation inputs must bind unique compiled Stage 3 occurrences",
        )
    indexed = tuple(
        {
            (point.decision_date, point.asset_id): point
            for point in item.points
        }
        for item in inputs
    )
    if any(len(points) != len(item.points) for points, item in zip(indexed, inputs, strict=True)):
        raise V022RuntimeDataError(
            "aggregation_input_duplicate_point",
            "Aggregation input contains duplicate decision-date Asset identities",
        )
    identities = set(indexed[0])
    if not identities or any(set(item) != identities for item in indexed[1:]):
        raise V022RuntimeDataError(
            "aggregation_input_panel_mismatch",
            "Aggregation inputs must reproduce one exact decision-date Asset panel",
        )
    if family_key == "single_signal_identity" and len(inputs) != 1:
        raise V022RuntimeContractError(
            "aggregation_identity_cardinality",
            "single_signal_identity requires one exact Manifest",
        )
    recipe: Mapping[str, Any] | None = None
    if family_key in {"hierarchical_weighted_mean", "directional_weighted_vote"}:
        if recipe_resolver is None:
            raise V022RuntimeContractError(
                "aggregation_frozen_recipe_required",
                "Weighted Aggregation requires a frozen recipe registry",
            )
        recipe = recipe_resolver.resolve(
            family_key,
            parameter_preset_key,
            tuple(item.feature_variant_key for item in inputs),
        )
    elif family_key not in {"single_signal_identity", "flat_equal_weight_mean"}:
        raise V022RuntimeContractError(
            "aggregation_family_runtime_unsupported",
            f"Unsupported deterministic Aggregation Family: {family_key}",
        )

    complete = {
        identity
        for identity in identities
        if all(item[identity].signal_value is not None for item in indexed)
    }
    calculated: dict[tuple[date, uuid.UUID], Decimal] = {}
    if recipe is not None and complete:
        assert recipe_resolver is not None
        calculated = _execute_frozen_recipe(recipe_resolver, recipe, inputs, indexed, complete)
    elif recipe is None:
        for identity in complete:
            values = tuple(item[identity].signal_value for item in indexed)
            dimensions = (
                AggregationDimension(
                    "flat",
                    tuple(
                        WeightedAggregationInput(
                            input_key=input_.feature_variant_key,
                            value=value,
                            weight=Decimal(1) / Decimal(len(inputs)),
                        )
                        for input_, value in zip(inputs, values, strict=True)
                    ),
                    Decimal(1),
                ),
            )
            value = execute_deterministic_aggregation(family_key, dimensions)
            if value is None:
                raise V022RuntimeDataError(
                    "aggregation_complete_point_missing",
                    "A complete deterministic Aggregation produced a missing value",
                )
            calculated[identity] = value

    output: list[AggregationOutputPoint] = []
    for identity in sorted(identities, key=lambda item: (item[0], str(item[1]))):
        source_points = tuple(item[identity] for item in indexed)
        if len({item.asset_key for item in source_points}) != 1:
            raise V022RuntimeDataError(
                "aggregation_asset_key_drift",
                "Frozen Asset identity maps to inconsistent Asset keys",
            )
        output.append(
            AggregationOutputPoint(
                asset_id=identity[1],
                asset_key=source_points[0].asset_key,
                decision_date=identity[0],
                signal_value=calculated.get(identity),
                known_at=max(item.known_at for item in source_points).astimezone(UTC),
                input_revision=sha256_hexdigest(
                    {
                        "ordered_inputs": [
                            {
                                "ordinal": input_.ordinal,
                                "manifest_hash": input_.manifest_hash,
                                "input_revision": point.input_revision,
                            }
                            for input_, point in zip(inputs, source_points, strict=True)
                        ]
                    }
                ),
                missing_reason=(
                    None if identity in calculated else "aggregation_input_missing"
                ),
            )
        )
    _validate_cross_section_minimum(tuple(output))
    fingerprint = sha256_hexdigest(
        {
            "family_key": family_key,
            "parameter_preset_key": parameter_preset_key,
            "ordered_inputs": [
                {
                    "occurrence_id": item.compiled_feature_occurrence_id,
                    "ordinal": item.ordinal,
                    "manifest_hash": item.manifest_hash,
                }
                for item in inputs
            ],
            "points": output,
        }
    )
    return AggregationCalculation(
        family_key=family_key,
        parameter_preset_key=parameter_preset_key,
        points=tuple(output),
        calculation_fingerprint=fingerprint,
    )


def encode_final_signal_numeric_parquet(
    points: tuple[AggregationOutputPoint, ...],
) -> bytes:
    if not points:
        raise V022RuntimeDataError(
            "aggregation_output_empty",
            "Aggregation output cannot publish an empty Payload",
        )
    ordered = tuple(sorted(points, key=lambda item: (item.decision_date, str(item.asset_id))))
    if ordered != points:
        raise V022RuntimeContractError(
            "aggregation_output_not_canonical",
            "Aggregation output must already use canonical decision-date Asset order",
        )
    schema = _final_signal_arrow_schema()
    try:
        table = pa.Table.from_pylist(
            [
                {
                    "decision_date": item.decision_date,
                    "asset_id": str(item.asset_id),
                    "signal_value": item.signal_value,
                    "known_at": item.known_at.astimezone(UTC),
                    "input_revision": item.input_revision,
                    "missing_reason": item.missing_reason,
                }
                for item in points
            ],
            schema=schema,
        )
    except (pa.ArrowInvalid, pa.ArrowTypeError) as error:
        raise V022RuntimeDataError(
            "aggregation_output_schema_invalid",
            "Aggregation output values cannot satisfy final_signal_numeric v1",
        ) from error
    buffer = io.BytesIO()
    pq.write_table(
        table,
        buffer,
        compression="zstd",
        use_dictionary=False,
        version="2.6",
        write_statistics=True,
    )
    return buffer.getvalue()


def _final_signal_arrow_schema() -> pa.Schema:
    return pa.schema(
        [
            pa.field("decision_date", pa.date32(), nullable=False),
            pa.field("asset_id", pa.string(), nullable=False),
            pa.field("signal_value", pa.decimal128(38, 18), nullable=True),
            pa.field("known_at", pa.timestamp("us", tz="UTC"), nullable=False),
            pa.field("input_revision", pa.string(), nullable=False),
            pa.field("missing_reason", pa.string(), nullable=True),
        ]
    )


def _execute_frozen_recipe(
    resolver: FrozenAggregationRecipeResolver,
    record: Mapping[str, Any],
    inputs: tuple[VerifiedAggregationInput, ...],
    indexed: tuple[dict[tuple[date, uuid.UUID], SignalManifestPoint], ...],
    complete: set[tuple[date, uuid.UUID]],
) -> dict[tuple[date, uuid.UUID], Decimal]:
    recipe = record["legacy_recipe"]
    by_variant = {
        input_.feature_variant_key: (input_, points)
        for input_, points in zip(inputs, indexed, strict=True)
    }
    signal_points: dict[str, tuple[AggregationSignalPoint, ...]] = {}
    used_variants: set[str] = set()
    for dimension in recipe["dimensions"]:
        for component in dimension["components"]:
            variant_key = str(component["mapped_signal_variant_key"])
            legacy_key = str(component["legacy_signal_key"])
            if legacy_key in signal_points or variant_key not in by_variant:
                raise V022RuntimeContractError(
                    "aggregation_frozen_recipe_invalid",
                    "Frozen recipe does not map one unique selected input per component",
                )
            used_variants.add(variant_key)
            _, points = by_variant[variant_key]
            signal_points[legacy_key] = tuple(
                AggregationSignalPoint(
                    asset_id=points[identity].asset_id,
                    asset_key=points[identity].asset_key,
                    observation_date=points[identity].decision_date,
                    score=cast(Decimal, points[identity].signal_value),
                )
                for identity in sorted(complete, key=lambda item: (item[0], str(item[1])))
            )
    if used_variants != set(by_variant):
        raise V022RuntimeContractError(
            "aggregation_frozen_recipe_input_mismatch",
            "Frozen recipe does not consume every selected input exactly once",
        )
    result = resolver.runtime.execute(str(record["legacy_key"]), signal_points)
    calculated = {
        (point.observation_date, point.asset_id): point.score for point in result.points
    }
    if set(calculated) != complete:
        raise V022RuntimeDataError(
            "aggregation_frozen_recipe_output_panel_mismatch",
            "Frozen recipe output differs from its complete input panel",
        )
    return calculated


def _validate_cross_section_minimum(
    points: tuple[AggregationOutputPoint, ...],
) -> None:
    present_by_date: defaultdict[date, int] = defaultdict(int)
    all_dates: set[date] = set()
    for point in points:
        all_dates.add(point.decision_date)
        if point.signal_value is not None:
            present_by_date[point.decision_date] += 1
    if all_dates and not any(present_by_date[item] >= 2 for item in all_dates):
        raise V022RuntimeDataError(
            "aggregation_cross_section_too_small",
            "Aggregation output contains no decision date with two finite Asset values",
            details={"decision_dates": [item.isoformat() for item in sorted(all_dates)]},
        )


def _manifest_header(
    connection: Connection, payload_manifest_id: uuid.UUID
) -> RowMapping:
    row = connection.execute(
        text(
            """
            SELECT manifest.payload_manifest_id,manifest.artifact_id,
                   manifest.payload_contract_version_id,
                   manifest.physical_encoding_version_id,
                   manifest.producer_artifact_id,
                   manifest.producer_output_port_key,
                   manifest.logical_payload_fingerprint,manifest.manifest_hash,
                   manifest.partition_count,manifest.byte_size,
                   manifest.row_or_item_count,manifest.coverage_document,
                   manifest.materialization_state,
                   artifact.artifact_type AS manifest_artifact_type,
                   artifact.status AS manifest_artifact_status,
                   producer.status AS producer_artifact_status,
                   family.contract_key,contract.version_number AS contract_version,
                   contract.artifact_id AS contract_artifact_id,
                   contract.schema_document,contract_artifact.status AS contract_artifact_status,
                   encoding.encoding_key,encoding.version_number AS encoding_version,
                   encoding.artifact_id AS encoding_artifact_id,
                   encoding.file_extension,encoding_artifact.status AS encoding_artifact_status
              FROM data.payload_manifest manifest
              JOIN lineage.artifact artifact
                ON artifact.artifact_id=manifest.artifact_id
              JOIN lineage.artifact producer
                ON producer.artifact_id=manifest.producer_artifact_id
              JOIN data.payload_contract_version contract
                ON contract.payload_contract_version_id=
                   manifest.payload_contract_version_id
              JOIN data.payload_contract_family family
                ON family.payload_contract_family_id=
                   contract.payload_contract_family_id
              JOIN lineage.artifact contract_artifact
                ON contract_artifact.artifact_id=contract.artifact_id
              JOIN data.physical_encoding_version encoding
                ON encoding.physical_encoding_version_id=
                   manifest.physical_encoding_version_id
              JOIN lineage.artifact encoding_artifact
                ON encoding_artifact.artifact_id=encoding.artifact_id
             WHERE manifest.payload_manifest_id=:manifest
            """
        ),
        {"manifest": payload_manifest_id},
    ).mappings().one_or_none()
    if row is None:
        raise V022RuntimeDataError(
            "aggregation_manifest_not_found",
            "Exact Aggregation input Payload Manifest does not exist",
        )
    return row


def _manifest_partitions(
    connection: Connection, payload_manifest_id: uuid.UUID
) -> tuple[RowMapping, ...]:
    return tuple(
        connection.execute(
            text(
                """
                SELECT link.ordinal,partition.payload_partition_id,
                       partition.partition_descriptor_hash,
                       partition.byte_size AS partition_byte_size,
                       partition.row_or_item_count,partition.partition_key,
                       partition.coverage_document,partition.statistics,
                       object.object_content_hash,object.storage_uri,
                       object.byte_size AS object_byte_size,object.object_state,
                       object.verification_status,object.verified_at,
                       encoding.file_extension
                  FROM data.payload_manifest manifest
                  JOIN data.physical_encoding_version encoding
                    ON encoding.physical_encoding_version_id=
                       manifest.physical_encoding_version_id
                  JOIN data.payload_manifest_partition link
                    ON link.payload_manifest_id=manifest.payload_manifest_id
                  JOIN data.payload_partition partition
                    ON partition.payload_partition_id=link.payload_partition_id
                  JOIN data.payload_object object
                    ON object.payload_object_id=partition.payload_object_id
                 WHERE manifest.payload_manifest_id=:manifest
                 ORDER BY link.ordinal
                """
            ),
            {"manifest": payload_manifest_id},
        ).mappings()
    )


def _validate_manifest_header(
    header: RowMapping,
    *,
    expected_manifest_hash: str,
    expected_artifact_id: uuid.UUID,
    partition_count: int,
) -> None:
    schema = header["schema_document"]
    if (
        header["artifact_id"] != expected_artifact_id
        or header["manifest_hash"] != expected_manifest_hash
        or header["manifest_artifact_type"] != OUTPUT_ARTIFACT_TYPE
        or header["manifest_artifact_status"] != "published"
        or header["producer_artifact_status"] != "published"
        or header["contract_artifact_status"] != "published"
        or header["encoding_artifact_status"] != "published"
        or header["materialization_state"] != "materialized"
    ):
        raise V022RuntimeDataError(
            "aggregation_manifest_identity_invalid",
            "Aggregation input Manifest is not its exact published materialized identity",
        )
    if (
        header["contract_key"] != FINAL_SIGNAL_CONTRACT_KEY
        or header["contract_version"] != FINAL_SIGNAL_CONTRACT_VERSION
        or not isinstance(schema, dict)
        or schema.get("value_field") != "signal_value"
        or header["encoding_key"] != CANONICAL_ENCODING_KEY
        or header["encoding_version"] != CANONICAL_ENCODING_VERSION
        or header["file_extension"] != "parquet"
    ):
        raise V022RuntimeContractError(
            "aggregation_manifest_contract_invalid",
            "Aggregation input must use final_signal_numeric v1 canonical Parquet",
        )
    if partition_count < 1 or header["partition_count"] != partition_count:
        raise V022RuntimeDataError(
            "aggregation_manifest_partition_count_mismatch",
            "Payload Manifest partition projection is incomplete",
        )


def _parquet_asset_ids(content: bytes, file_extension: str) -> set[uuid.UUID]:
    if file_extension != "parquet":
        raise V022RuntimeContractError(
            "aggregation_payload_encoding_unsupported",
            "Aggregation runtime supports canonical Parquet only",
        )
    try:
        table = pq.read_table(io.BytesIO(content), columns=["asset_id"])
        return {uuid.UUID(str(value)) for value in table.column("asset_id").to_pylist()}
    except Exception as error:
        raise V022RuntimeDataError(
            "aggregation_payload_asset_scan_failed",
            "Cannot resolve frozen Asset identities from Aggregation input",
        ) from error


def _validate_manifest_catalog_membership(
    connection: Connection,
    *,
    catalog_release_id: uuid.UUID,
    header: RowMapping,
) -> None:
    memberships = connection.execute(
        text(
            """
            SELECT component_artifact_id,component_kind,component_key,component_version
              FROM workspace.v022_catalog_release_component
             WHERE catalog_release_id=:release
               AND component_artifact_id=ANY(:artifacts)
            """
        ),
        {
            "release": catalog_release_id,
            "artifacts": [
                header["contract_artifact_id"],
                header["encoding_artifact_id"],
            ],
        },
    ).mappings().all()
    expected = {
        (
            header["contract_artifact_id"],
            "payload_contract_version",
            FINAL_SIGNAL_CONTRACT_KEY,
            FINAL_SIGNAL_CONTRACT_VERSION,
        ),
        (
            header["encoding_artifact_id"],
            "physical_encoding_version",
            CANONICAL_ENCODING_KEY,
            CANONICAL_ENCODING_VERSION,
        ),
    }
    actual = {
        (
            row["component_artifact_id"],
            row["component_kind"],
            row["component_key"],
            row["component_version"],
        )
        for row in memberships
    }
    if actual != expected:
        raise V022RuntimeContractError(
            "aggregation_manifest_catalog_unpinned",
            "Input Payload Contract or encoding is outside the Graph-pinned Catalog Release",
        )


def _validate_canonical_point_order(
    points: Sequence[SignalManifestPoint],
) -> None:
    identities = tuple((item.decision_date, str(item.asset_id)) for item in points)
    if not identities or identities != tuple(sorted(identities)):
        raise V022RuntimeDataError(
            "aggregation_payload_order_invalid",
            "final_signal_numeric rows require canonical decision-date Asset order",
        )
    if len(identities) != len(set(identities)):
        raise V022RuntimeDataError(
            "aggregation_payload_duplicate_identity",
            "final_signal_numeric contains duplicate primary keys",
        )


def _validate_partition_coverage(
    row: RowMapping, points: tuple[SignalManifestPoint, ...]
) -> None:
    expected = _coverage_document(points)
    if (
        row["row_or_item_count"] != len(points)
        or row["coverage_document"] != expected
    ):
        raise V022RuntimeDataError(
            "aggregation_partition_coverage_mismatch",
            "Payload Partition coverage differs from its canonical rows",
        )


def _validate_manifest_coverage(
    document: object, points: tuple[SignalManifestPoint, ...]
) -> None:
    if document != _coverage_document(points):
        raise V022RuntimeDataError(
            "aggregation_manifest_coverage_mismatch",
            "Payload Manifest coverage differs from its canonical rows",
        )


def _coverage_document(
    points: Sequence[SignalManifestPoint | AggregationOutputPoint],
) -> dict[str, object]:
    sessions = sorted({item.decision_date for item in points})
    if not sessions:
        raise V022RuntimeDataError(
            "aggregation_payload_empty",
            "Aggregation Payload cannot have empty coverage",
        )
    return {
        "start": sessions[0].isoformat(),
        "end": sessions[-1].isoformat(),
        "session_count": len(sessions),
    }


def _load_work_context(
    engine: Engine,
    *,
    graph_run_id: uuid.UUID,
    claim: ClaimedGraphWork,
    worker_key: str,
) -> _AggregationWorkContext:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                """
                SELECT graph_run.graph_run_id,graph_run.compiled_research_graph_id,
                       graph_run.status AS graph_run_status,
                       graph_run.requested_range,
                       graph_run.environment_fingerprint AS graph_environment_fingerprint,
                       graph.catalog_release_id AS graph_catalog_release_id,
                       plan.catalog_release_id,plan.compiled_execution_data_context_id,
                       plan.physical_encoding_version_id AS plan_encoding_version_id,
                       plan.requested_range AS plan_requested_range,
                       plan.environment_fingerprint AS plan_environment_fingerprint,
                       plan_artifact.status AS plan_artifact_status,
                       execution_context.compiled_research_graph_id AS context_graph_id,
                       context_artifact.status AS context_artifact_status,
                       consumer.occurrence_kind,consumer.occurrence_key,
                       consumer.binding_disposition,consumer.released_at,
                       work.graph_work_item_id,work.work_kind,work.status AS work_status,
                       work.execution_fingerprint,work.lease_owner,
                       work.lease_expires_at,work.lease_expires_at>now() AS lease_active,
                       work.fencing_token,
                       work.cancel_requested_at,
                       binding.compiled_aggregation_instance_id,
                       binding.aggregation_run_id,binding.binding_disposition
                         AS aggregation_binding_disposition,
                       aggregation_run.artifact_id AS aggregation_run_artifact_id,
                       aggregation_run.aggregation_version_id,
                       aggregation_run.parameter_preset_version_id,
                       aggregation_run.execution_fingerprint
                         AS aggregation_execution_fingerprint,
                       aggregation_run.resolved_parameters,
                       aggregation_run.executor_version,
                       aggregation_run.environment_fingerprint,
                       aggregation_run.status AS aggregation_run_status,
                       run_artifact.artifact_type AS aggregation_run_artifact_type,
                       run_artifact.artifact_key AS aggregation_run_artifact_key,
                       run_artifact.version_number AS aggregation_run_artifact_version,
                       run_artifact.status AS aggregation_run_artifact_status,
                       instance.compiled_research_graph_id AS instance_graph_id,
                       instance.aggregation_version_id AS instance_aggregation_version_id,
                       instance.parameter_preset_version_id
                         AS instance_parameter_preset_version_id,
                       instance.output_payload_contract_version_id,
                       aggregation_version.artifact_id AS aggregation_version_artifact_id,
                       aggregation_version.execution_mode,
                       aggregation_version.implementation_key,
                       aggregation_version_artifact.status
                         AS aggregation_version_artifact_status,
                       family.family_key,
                       preset_definition.parameter_preset_key,
                       preset_version.semantics AS parameter_preset_semantics,
                       contract_family.contract_key AS output_contract_key,
                       contract.version_number AS output_contract_version,
                       contract.artifact_id AS output_contract_artifact_id,
                       contract_artifact.status AS output_contract_artifact_status,
                       encoding.physical_encoding_version_id,
                       encoding.artifact_id AS encoding_artifact_id,
                       encoding_artifact.status AS encoding_artifact_status
                  FROM workspace.v022_graph_work_consumer consumer
                  JOIN workspace.v022_graph_run graph_run
                    ON graph_run.graph_run_id=consumer.graph_run_id
                  JOIN workspace.compiled_research_graph graph
                    ON graph.compiled_research_graph_id=
                       graph_run.compiled_research_graph_id
                  JOIN experiment.v022_suite_runtime_plan plan
                    ON plan.graph_run_id=graph_run.graph_run_id
                  JOIN lineage.artifact plan_artifact
                    ON plan_artifact.artifact_id=plan.artifact_id
                  JOIN workspace.v022_compiled_execution_data_context execution_context
                    ON execution_context.compiled_execution_data_context_id=
                       plan.compiled_execution_data_context_id
                  JOIN lineage.artifact context_artifact
                    ON context_artifact.artifact_id=execution_context.artifact_id
                  JOIN workspace.v022_graph_work_item work
                    ON work.graph_work_item_id=consumer.graph_work_item_id
                  JOIN aggregation.graph_run_aggregation_binding binding
                    ON binding.graph_run_id=consumer.graph_run_id
                   AND binding.graph_work_item_id=consumer.graph_work_item_id
                  JOIN aggregation.aggregation_run aggregation_run
                    ON aggregation_run.aggregation_run_id=binding.aggregation_run_id
                  JOIN lineage.artifact run_artifact
                    ON run_artifact.artifact_id=aggregation_run.artifact_id
                  JOIN workspace.compiled_aggregation_instance instance
                    ON instance.compiled_aggregation_instance_id=
                       binding.compiled_aggregation_instance_id
                  JOIN aggregation.aggregation_version aggregation_version
                    ON aggregation_version.aggregation_version_id=
                       instance.aggregation_version_id
                  JOIN lineage.artifact aggregation_version_artifact
                    ON aggregation_version_artifact.artifact_id=
                       aggregation_version.artifact_id
                  JOIN aggregation.aggregation_family family
                    ON family.aggregation_family_id=
                       aggregation_version.aggregation_family_id
                  LEFT JOIN aggregation.parameter_preset_version preset_version
                    ON preset_version.parameter_preset_version_id=
                       instance.parameter_preset_version_id
                  LEFT JOIN aggregation.parameter_preset_definition preset_definition
                    ON preset_definition.parameter_preset_definition_id=
                       preset_version.parameter_preset_definition_id
                  JOIN data.payload_contract_version contract
                    ON contract.payload_contract_version_id=
                       instance.output_payload_contract_version_id
                  JOIN data.payload_contract_family contract_family
                    ON contract_family.payload_contract_family_id=
                       contract.payload_contract_family_id
                  JOIN lineage.artifact contract_artifact
                    ON contract_artifact.artifact_id=contract.artifact_id
                  JOIN data.physical_encoding_version encoding
                    ON encoding.encoding_key=:encoding_key
                   AND encoding.version_number=:encoding_version
                  JOIN lineage.artifact encoding_artifact
                    ON encoding_artifact.artifact_id=encoding.artifact_id
                 WHERE consumer.graph_run_id=:graph_run
                   AND consumer.graph_work_item_id=:work_item
                """
            ),
            {
                "graph_run": graph_run_id,
                "work_item": claim.graph_work_item_id,
                "encoding_key": CANONICAL_ENCODING_KEY,
                "encoding_version": CANONICAL_ENCODING_VERSION,
            },
        ).mappings().one_or_none()
        if row is None:
            raise V022RuntimeContractError(
                "aggregation_work_binding_missing",
                "GraphWork lacks one exact Aggregation Run binding",
            )
        _validate_work_context_row(row, claim=claim, worker_key=worker_key)
        inputs = _load_aggregation_inputs(
            connection,
            graph_run_id=graph_run_id,
            catalog_release_id=row["catalog_release_id"],
            compiled_aggregation_instance_id=row[
                "compiled_aggregation_instance_id"
            ],
            aggregation_run_id=row["aggregation_run_id"],
        )
        asset_keys = _execution_context_asset_keys(
            connection,
            compiled_execution_data_context_id=row[
                "compiled_execution_data_context_id"
            ],
        )
        _validate_work_catalog_membership(connection, row)
        _validate_aggregation_run_lineage(
            connection,
            aggregation_run_artifact_id=row["aggregation_run_artifact_id"],
            aggregation_version_artifact_id=row[
                "aggregation_version_artifact_id"
            ],
            inputs=inputs,
        )
    parameter_preset_key = _local_preset_key(
        row["family_key"], row["parameter_preset_key"]
    )
    expected_parameters: Mapping[str, object] = row["parameter_preset_semantics"] or {}
    if row["resolved_parameters"] != expected_parameters:
        raise V022RuntimeContractError(
            "aggregation_resolved_parameters_drift",
            "Aggregation Run parameters differ from the exact compiled Preset",
        )
    return _AggregationWorkContext(
        graph_run_id=graph_run_id,
        graph_work_item_id=claim.graph_work_item_id,
        fencing_token=claim.fencing_token,
        worker_key=worker_key,
        execution_fingerprint=row["execution_fingerprint"],
        catalog_release_id=row["catalog_release_id"],
        aggregation_run_id=row["aggregation_run_id"],
        aggregation_run_artifact_id=row["aggregation_run_artifact_id"],
        aggregation_version_id=row["aggregation_version_id"],
        aggregation_version_artifact_id=row["aggregation_version_artifact_id"],
        output_payload_contract_version_id=row[
            "output_payload_contract_version_id"
        ],
        physical_encoding_version_id=row["physical_encoding_version_id"],
        family_key=row["family_key"],
        parameter_preset_key=parameter_preset_key,
        resolved_parameters=row["resolved_parameters"],
        requested_range=row["requested_range"],
        executor_version=row["executor_version"],
        environment_fingerprint=row["environment_fingerprint"],
        asset_keys=asset_keys,
        inputs=inputs,
    )


def _validate_work_context_row(
    row: RowMapping,
    *,
    claim: ClaimedGraphWork,
    worker_key: str,
) -> None:
    expected_occurrence = f"aggregation:{row['compiled_aggregation_instance_id']}"
    active = (
        row["graph_run_status"] == "running"
        and row["occurrence_kind"] == "aggregation"
        and row["occurrence_key"] == expected_occurrence
        and row["binding_disposition"] == "execute"
        and row["released_at"] is None
        and row["work_kind"] == "aggregation"
        and row["work_status"] == "running"
        and row["lease_owner"] == worker_key
        and row["fencing_token"] == claim.fencing_token
        and row["lease_expires_at"] is not None
        and row["lease_active"] is True
        and row["cancel_requested_at"] is None
    )
    if not active:
        raise V022RuntimeContractError(
            "aggregation_work_fence_invalid",
            "Aggregation GraphWork lease is stale, released, cancelled, or not exact",
        )
    if (
        row["aggregation_binding_disposition"] != "executed"
        or row["aggregation_run_status"] != "running"
        or row["aggregation_execution_fingerprint"] != row["execution_fingerprint"]
        or row["aggregation_run_artifact_type"] != AGGREGATION_RUN_ARTIFACT_TYPE
        or row["aggregation_run_artifact_key"] != str(row["aggregation_run_id"])
        or row["aggregation_run_artifact_version"] != 1
        or row["aggregation_run_artifact_status"] != "published"
    ):
        raise V022RuntimeContractError(
            "aggregation_run_identity_invalid",
            "GraphWork is not bound to its exact published running Aggregation Run",
        )
    if (
        row["instance_graph_id"] != row["compiled_research_graph_id"]
        or row["context_graph_id"] != row["compiled_research_graph_id"]
        or row["catalog_release_id"] != row["graph_catalog_release_id"]
        or row["plan_artifact_status"] != "published"
        or row["context_artifact_status"] != "published"
        or row["plan_requested_range"] != row["requested_range"]
        or row["plan_environment_fingerprint"]
        != row["graph_environment_fingerprint"]
        or row["aggregation_version_id"] != row["instance_aggregation_version_id"]
        or row["parameter_preset_version_id"]
        != row["instance_parameter_preset_version_id"]
        or row["execution_mode"] != "deterministic"
        or row["aggregation_version_artifact_status"] != "published"
        or row["output_contract_key"] != FINAL_SIGNAL_CONTRACT_KEY
        or row["output_contract_version"] != FINAL_SIGNAL_CONTRACT_VERSION
        or row["output_contract_artifact_status"] != "published"
        or row["encoding_artifact_status"] != "published"
        or row["physical_encoding_version_id"] != row["plan_encoding_version_id"]
        or row["environment_fingerprint"] != row["graph_environment_fingerprint"]
    ):
        raise V022RuntimeContractError(
            "aggregation_compiled_identity_mismatch",
            "Aggregation Run differs from its exact compiled deterministic identity",
        )
    expected_implementation = {
        "single_signal_identity": "style_rotation.v022.aggregation.single_signal_identity_v1",
        "flat_equal_weight_mean": "style_rotation.v022.aggregation.flat_equal_weight_mean_v1",
        "hierarchical_weighted_mean": (
            "style_rotation.v022.aggregation.hierarchical_weighted_mean_v1"
        ),
        "directional_weighted_vote": (
            "style_rotation.v022.aggregation.directional_weighted_vote_v1"
        ),
    }.get(row["family_key"])
    if expected_implementation is None or row["implementation_key"] != expected_implementation:
        raise V022RuntimeContractError(
            "aggregation_implementation_not_frozen",
            "Aggregation Version implementation is not supported by this executor",
        )


def _load_aggregation_inputs(
    connection: Connection,
    *,
    graph_run_id: uuid.UUID,
    catalog_release_id: uuid.UUID,
    compiled_aggregation_instance_id: uuid.UUID,
    aggregation_run_id: uuid.UUID,
) -> tuple[_AggregationInputBinding, ...]:
    rows = connection.execute(
        text(
            """
            SELECT compiled.ordinal,compiled.slot_key,
                   compiled.compiled_feature_occurrence_id,
                   variant.variant_key,
                   run_input.payload_manifest_id,run_input.manifest_hash,
                   manifest.artifact_id AS manifest_artifact_id
              FROM workspace.compiled_aggregation_input compiled
              JOIN workspace.compiled_feature_occurrence occurrence
                ON occurrence.compiled_feature_occurrence_id=
                   compiled.compiled_feature_occurrence_id
              JOIN processing.feature_version feature_version
                ON feature_version.feature_version_id=occurrence.feature_version_id
              JOIN processing.feature_variant variant
                ON variant.feature_variant_id=feature_version.feature_variant_id
              LEFT JOIN aggregation.aggregation_run_input run_input
                ON run_input.aggregation_run_id=:aggregation_run
               AND run_input.slot_key=compiled.slot_key
               AND run_input.ordinal=compiled.ordinal
              LEFT JOIN data.payload_manifest manifest
                ON manifest.payload_manifest_id=run_input.payload_manifest_id
             WHERE compiled.compiled_aggregation_instance_id=:instance
             ORDER BY compiled.ordinal,compiled.slot_key
            """
        ),
        {
            "aggregation_run": aggregation_run_id,
            "instance": compiled_aggregation_instance_id,
        },
    ).mappings().all()
    run_input_count = connection.scalar(
        text(
            "SELECT count(*) FROM aggregation.aggregation_run_input "
            "WHERE aggregation_run_id=:run"
        ),
        {"run": aggregation_run_id},
    )
    if (
        not rows
        or run_input_count != len(rows)
        or tuple(row["ordinal"] for row in rows) != tuple(range(len(rows)))
        or any(row["payload_manifest_id"] is None for row in rows)
    ):
        raise V022RuntimeContractError(
            "aggregation_run_input_projection_invalid",
            "Aggregation Run inputs do not exactly reproduce compiled ordered inputs",
        )
    result = []
    for row in rows:
        expected_manifest_id, expected_artifact_id = _expected_occurrence_manifest(
            connection,
            graph_run_id=graph_run_id,
            catalog_release_id=catalog_release_id,
            occurrence_id=row["compiled_feature_occurrence_id"],
        )
        if (
            row["payload_manifest_id"] != expected_manifest_id
            or row["manifest_artifact_id"] != expected_artifact_id
        ):
            raise V022RuntimeContractError(
                "aggregation_occurrence_manifest_mismatch",
                "Aggregation Run input is not the exact Manifest of its compiled occurrence",
            )
        result.append(
            _AggregationInputBinding(
                compiled_feature_occurrence_id=row[
                    "compiled_feature_occurrence_id"
                ],
                feature_variant_key=row["variant_key"],
                slot_key=row["slot_key"],
                ordinal=row["ordinal"],
                payload_manifest_id=row["payload_manifest_id"],
                manifest_artifact_id=row["manifest_artifact_id"],
                manifest_hash=row["manifest_hash"],
            )
        )
    return tuple(result)


def _expected_occurrence_manifest(
    connection: Connection,
    *,
    graph_run_id: uuid.UUID,
    catalog_release_id: uuid.UUID,
    occurrence_id: uuid.UUID,
) -> tuple[uuid.UUID, uuid.UUID]:
    chain = connection.execute(
        text(
            """
            WITH RECURSIVE chain AS (
              SELECT occurrence.compiled_feature_occurrence_id,
                     occurrence.feature_version_id,occurrence.stage_no,
                     occurrence.production_kind,occurrence.source_occurrence_id,
                     occurrence.compiled_graph_node_id,occurrence.output_port_key
                FROM workspace.compiled_feature_occurrence occurrence
               WHERE occurrence.compiled_feature_occurrence_id=:occurrence
              UNION ALL
              SELECT source.compiled_feature_occurrence_id,
                     source.feature_version_id,source.stage_no,
                     source.production_kind,source.source_occurrence_id,
                     source.compiled_graph_node_id,source.output_port_key
                FROM workspace.compiled_feature_occurrence source
                JOIN chain ON source.compiled_feature_occurrence_id=
                              chain.source_occurrence_id
            )
            SELECT * FROM chain ORDER BY stage_no DESC
            """
        ),
        {"occurrence": occurrence_id},
    ).mappings().all()
    if not chain or chain[0]["compiled_feature_occurrence_id"] != occurrence_id:
        raise V022RuntimeContractError(
            "aggregation_compiled_occurrence_missing",
            "Exact compiled Aggregation input occurrence does not exist",
        )
    feature_version_id = chain[0]["feature_version_id"]
    for current, following in zip(chain, chain[1:], strict=False):
        if (
            current["production_kind"] != "layer_projection"
            or current["source_occurrence_id"]
            != following["compiled_feature_occurrence_id"]
            or current["stage_no"] != following["stage_no"] + 1
            or current["feature_version_id"] != feature_version_id
            or following["feature_version_id"] != feature_version_id
        ):
            raise V022RuntimeContractError(
                "aggregation_projection_chain_invalid",
                "Layer projection is not one exact same-Feature compiled lineage chain",
            )
    producer = chain[-1]
    if producer["production_kind"] == "raw_input":
        raise V022RuntimeContractError(
            "aggregation_raw_manifest_binding_missing",
            "Raw-input projection has no exact runtime Manifest binding; Planner must supply one",
        )
    if producer["production_kind"] != "node_output":
        raise V022RuntimeContractError(
            "aggregation_occurrence_producer_invalid",
            "Aggregation input occurrence does not resolve to a Node output",
        )
    row = connection.execute(
        text(
            """
            SELECT output.payload_manifest_id,manifest.artifact_id,
                   manifest.producer_artifact_id,node_run.artifact_id AS node_run_artifact_id,
                   node_run.node_version_id,
                   compiled_node.node_version_id AS compiled_node_version_id,
                   node_version.artifact_id AS node_version_artifact_id,
                   node_run.status AS node_run_status,
                   node_artifact.status AS node_run_artifact_status,
                   work.status AS node_work_status
              FROM processing.graph_run_node_binding binding
              JOIN workspace.compiled_graph_node compiled_node
                ON compiled_node.compiled_graph_node_id=
                   binding.compiled_graph_node_id
              JOIN processing.node_run node_run
                ON node_run.node_run_id=binding.node_run_id
              JOIN processing.node_version node_version
                ON node_version.node_version_id=node_run.node_version_id
              JOIN lineage.artifact node_artifact
                ON node_artifact.artifact_id=node_run.artifact_id
              JOIN processing.node_run_output output
                ON output.node_run_id=node_run.node_run_id
               AND output.output_port_key=:output_port
              JOIN data.payload_manifest manifest
                ON manifest.payload_manifest_id=output.payload_manifest_id
              JOIN workspace.v022_graph_work_item work
                ON work.graph_work_item_id=binding.graph_work_item_id
             WHERE binding.graph_run_id=:graph_run
               AND binding.compiled_graph_node_id=:compiled_node
            """
        ),
        {
            "graph_run": graph_run_id,
            "compiled_node": producer["compiled_graph_node_id"],
            "output_port": producer["output_port_key"],
        },
    ).mappings().one_or_none()
    if (
        row is None
        or row["producer_artifact_id"] != row["node_run_artifact_id"]
        or row["node_version_id"] != row["compiled_node_version_id"]
        or row["node_run_status"] != "completed"
        or row["node_run_artifact_status"] != "published"
        or row["node_work_status"] not in {"completed", "reused"}
    ):
        raise V022RuntimeContractError(
            "aggregation_upstream_node_output_unpublished",
            "Compiled input does not resolve to an exact completed Node output Manifest",
        )
    membership = connection.scalar(
        text(
            """
            SELECT count(*) FROM workspace.v022_catalog_release_component
             WHERE catalog_release_id=:release
               AND component_artifact_id=:artifact
               AND component_kind='processing_node_version'
            """
        ),
        {
            "release": catalog_release_id,
            "artifact": row["node_version_artifact_id"],
        },
    )
    if membership != 1:
        raise V022RuntimeContractError(
            "aggregation_upstream_node_catalog_unpinned",
            "Upstream Node Version is outside the Graph-pinned Catalog Release",
        )
    return row["payload_manifest_id"], row["artifact_id"]


def _validate_aggregation_run_lineage(
    connection: Connection,
    *,
    aggregation_run_artifact_id: uuid.UUID,
    aggregation_version_artifact_id: uuid.UUID,
    inputs: tuple[_AggregationInputBinding, ...],
) -> None:
    dependencies = connection.execute(
        text(
            """
            SELECT depends_on_artifact_id,role,ordinal
              FROM lineage.artifact_dependency
             WHERE artifact_id=:artifact
             ORDER BY ordinal,role,depends_on_artifact_id
            """
        ),
        {"artifact": aggregation_run_artifact_id},
    ).mappings().all()
    expected = {
        (aggregation_version_artifact_id, "aggregation_version", 0),
        *{
            (item.manifest_artifact_id, "aggregation_input", item.ordinal + 1)
            for item in inputs
        },
    }
    actual = {
        (row["depends_on_artifact_id"], row["role"], row["ordinal"])
        for row in dependencies
    }
    if actual != expected:
        raise V022RuntimeContractError(
            "aggregation_run_lineage_invalid",
            "Aggregation Run Artifact does not freeze its exact Version and input Manifests",
        )


def _execution_context_asset_keys(
    connection: Connection,
    *,
    compiled_execution_data_context_id: uuid.UUID,
) -> dict[uuid.UUID, str]:
    context = connection.execute(
        text(
            """
            SELECT context.asset_context_document,context.asset_set_definition_id,
                   context.explicit_asset_selection_id
              FROM workspace.v022_compiled_execution_data_context context
             WHERE context.compiled_execution_data_context_id=:context
            """
        ),
        {"context": compiled_execution_data_context_id},
    ).mappings().one()
    document = context["asset_context_document"]
    if document.get("selection_kind") == "fixed_asset_set":
        rows = connection.execute(
            text(
                """
                SELECT member.ordinal,security.security_id,security.security_key
                  FROM catalog.asset_set_member member
                  JOIN catalog.security security
                    ON security.security_id=member.security_id
                 WHERE member.asset_set_definition_id=:definition
                 ORDER BY member.ordinal
                """
            ),
            {"definition": context["asset_set_definition_id"]},
        ).mappings().all()
    elif document.get("selection_kind") == "dynamic_universe_snapshot":
        rows = connection.execute(
            text(
                """
                SELECT member.ordinal,security.security_id,security.security_key
                  FROM catalog.universe_snapshot_member member
                  JOIN catalog.security security
                    ON security.security_id=member.security_id
                 WHERE member.universe_snapshot_id=:snapshot
                 ORDER BY member.ordinal
                """
            ),
            {"snapshot": uuid.UUID(document["universe_snapshot_id"])},
        ).mappings().all()
    else:
        rows = connection.execute(
            text(
                """
                SELECT member.ordinal,security.security_id,security.security_key
                  FROM workspace.v022_explicit_asset_selection_member member
                  JOIN catalog.security security ON security.security_id=member.security_id
                 WHERE member.explicit_asset_selection_id=:selection
                 ORDER BY member.ordinal
                """
            ),
            {"selection": context["explicit_asset_selection_id"]},
        ).mappings().all()
    authoritative = tuple(
        (row["security_id"], row["security_key"]) for row in rows
    )
    documented = tuple(
        (uuid.UUID(item["security_id"]), item["security_key"])
        for item in document.get("members", [])
    )
    if (
        not authoritative
        or authoritative != documented
        or tuple(row["ordinal"] for row in rows) != tuple(range(len(rows)))
    ):
        raise V022RuntimeContractError(
            "aggregation_execution_asset_context_invalid",
            "Compiled Execution Data Context does not reproduce its exact Asset Set",
        )
    return dict(authoritative)


def _validate_work_catalog_membership(
    connection: Connection, row: RowMapping
) -> None:
    expected = {
        (row["aggregation_version_artifact_id"], "aggregation_version"),
        (row["output_contract_artifact_id"], "payload_contract_version"),
        (row["encoding_artifact_id"], "physical_encoding_version"),
    }
    memberships = connection.execute(
        text(
            """
            SELECT component_artifact_id,component_kind
              FROM workspace.v022_catalog_release_component
             WHERE catalog_release_id=:release
               AND component_artifact_id=ANY(:artifacts)
            """
        ),
        {
            "release": row["catalog_release_id"],
            "artifacts": [item[0] for item in expected],
        },
    ).mappings().all()
    actual = {
        (item["component_artifact_id"], item["component_kind"])
        for item in memberships
    }
    if actual != expected:
        raise V022RuntimeContractError(
            "aggregation_runtime_catalog_unpinned",
            "Aggregation Version, output Contract, or encoding is outside the Graph Catalog",
        )


def _local_preset_key(family_key: str, stored_key: str | None) -> str | None:
    if stored_key is None:
        return None
    prefix = f"{family_key}__"
    if not stored_key.startswith(prefix) or len(stored_key) == len(prefix):
        raise V022RuntimeContractError(
            "aggregation_parameter_preset_identity_invalid",
            "Aggregation Parameter Preset is not owned by its exact Family",
        )
    return stored_key[len(prefix) :]


def _prepare_aggregation_output(
    object_store: LocalPayloadObjectStore,
    *,
    context: _AggregationWorkContext,
    calculation: AggregationCalculation,
    content: bytes,
) -> _PreparedAggregationOutput:
    stored = object_store.publish(content, file_extension="parquet")
    if stored.content_hash != hashlib.sha256(content).hexdigest():
        raise V022RuntimeDataError(
            "aggregation_output_store_hash_mismatch",
            "Content-addressed store returned a different output hash",
        )
    partition_fields = {"aggregation_run_id": str(context.aggregation_run_id)}
    partition_key_hash = sha256_hexdigest(partition_fields)
    partition_key: Mapping[str, object] = {
        "fields": partition_fields,
        "partition_key_hash": partition_key_hash,
    }
    coverage = _coverage_document(calculation.points)
    descriptor_hash = sha256_hexdigest(
        {
            "object_content_hash": stored.content_hash,
            "payload_contract_version_id": context.output_payload_contract_version_id,
            "physical_encoding_version_id": context.physical_encoding_version_id,
            "partition_key_hash": partition_key_hash,
            "partition_key": partition_fields,
            "coverage": coverage,
            "row_count": len(calculation.points),
        }
    )
    payload_object_id = uuid.uuid5(
        uuid.NAMESPACE_URL, f"bird-v022:payload-object:{stored.content_hash}"
    )
    payload_partition_id = uuid.uuid5(
        uuid.NAMESPACE_URL, f"bird-v022:payload-partition:{descriptor_hash}"
    )
    logical_fingerprint = sha256_hexdigest(
        {
            "payload_contract_version_id": context.output_payload_contract_version_id,
            "calculation_fingerprint": calculation.calculation_fingerprint,
            "partition_descriptor_hash": descriptor_hash,
        }
    )
    manifest_hash = sha256_hexdigest(
        {
            "aggregation_run_id": context.aggregation_run_id,
            "output_port_key": FINAL_SIGNAL_OUTPUT_PORT,
            "physical_encoding_version_id": context.physical_encoding_version_id,
            "logical_payload_fingerprint": logical_fingerprint,
            "payload_partition_id": payload_partition_id,
            "partition_descriptor_hash": descriptor_hash,
        }
    )
    return _PreparedAggregationOutput(
        content=content,
        content_hash=stored.content_hash,
        storage_uri=stored.storage_uri,
        byte_size=stored.byte_size,
        row_count=len(calculation.points),
        missing_count=sum(item.signal_value is None for item in calculation.points),
        coverage_document=coverage,
        partition_key=partition_key,
        payload_object_id=payload_object_id,
        payload_partition_id=payload_partition_id,
        partition_descriptor_hash=descriptor_hash,
        payload_manifest_id=uuid.uuid5(
            uuid.NAMESPACE_URL, f"bird-v022:payload-manifest:{manifest_hash}"
        ),
        logical_payload_fingerprint=logical_fingerprint,
        manifest_hash=manifest_hash,
    )


def _publish_aggregation_output(
    engine: Engine,
    *,
    context: _AggregationWorkContext,
    calculation: AggregationCalculation,
    prepared: _PreparedAggregationOutput,
) -> PublishedAggregationOutput:
    semantic_payload: Mapping[str, object] = {
        "aggregation_run_id": context.aggregation_run_id,
        "graph_work_item_id": context.graph_work_item_id,
        "execution_fingerprint": context.execution_fingerprint,
        "family_key": context.family_key,
        "parameter_preset_key": context.parameter_preset_key,
        "payload_contract_version_id": context.output_payload_contract_version_id,
        "calculation_fingerprint": calculation.calculation_fingerprint,
        "logical_payload_fingerprint": prepared.logical_payload_fingerprint,
    }
    content_payload: Mapping[str, object] = {
        **semantic_payload,
        "physical_encoding_version_id": context.physical_encoding_version_id,
        "manifest_hash": prepared.manifest_hash,
        "partition_descriptor_hash": prepared.partition_descriptor_hash,
        "object_content_hash": prepared.content_hash,
        "coverage_document": prepared.coverage_document,
        "row_count": prepared.row_count,
        "missing_count": prepared.missing_count,
    }
    dependencies = (
        DependencyInput(
            context.aggregation_run_artifact_id, "producer_aggregation_run", 0
        ),
        *tuple(
            DependencyInput(item.manifest_artifact_id, "aggregation_input", item.ordinal + 1)
            for item in context.inputs
        ),
    )
    artifact_key = (
        f"aggregation-output:{context.aggregation_run_id}:{FINAL_SIGNAL_OUTPUT_PORT}"
    )
    with engine.begin() as connection:
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": f"v022-aggregation-output:{context.aggregation_run_id}"},
        )
        _lock_active_claim(connection, context)
        publication = ArtifactService(cast(Engine, _BoundConnection(connection))).publish(
            artifact_type=OUTPUT_ARTIFACT_TYPE,
            artifact_key=artifact_key,
            version_number=1,
            semantic_payload=semantic_payload,
            content_payload=content_payload,
            dependencies=dependencies,
            reason=f"publish deterministic Aggregation output {context.aggregation_run_id}",
            draft_writer=lambda draft_connection, artifact_id: _write_aggregation_manifest(
                draft_connection,
                artifact_id,
                context=context,
                prepared=prepared,
            ),
        )
        _lock_active_claim(connection, context)
        connection.execute(
            text(
                "SELECT workspace.v022_finish_graph_work("
                ":item,:worker,:fence,'completed',CAST(:details AS jsonb))"
            ),
            {
                "item": context.graph_work_item_id,
                "worker": context.worker_key,
                "fence": context.fencing_token,
                "details": _json(
                    {
                        "aggregation_run_id": str(context.aggregation_run_id),
                        "payload_manifest_id": str(prepared.payload_manifest_id),
                        "manifest_hash": prepared.manifest_hash,
                        "calculation_fingerprint": calculation.calculation_fingerprint,
                    }
                ),
            },
        )
        _verify_published_aggregation_output(
            connection,
            context=context,
            artifact_id=publication.artifact_id,
            prepared=prepared,
        )
    return PublishedAggregationOutput(
        aggregation_run_id=context.aggregation_run_id,
        graph_work_item_id=context.graph_work_item_id,
        artifact_id=publication.artifact_id,
        payload_manifest_id=prepared.payload_manifest_id,
        payload_partition_id=prepared.payload_partition_id,
        manifest_hash=prepared.manifest_hash,
        calculation_fingerprint=calculation.calculation_fingerprint,
        reused_publication=publication.reused,
    )


def _lock_active_claim(connection: Connection, context: _AggregationWorkContext) -> None:
    row = connection.execute(
        text(
            """
            SELECT work.status,work.lease_owner,work.lease_expires_at,
                   work.lease_expires_at>now() AS lease_active,
                   work.fencing_token,work.cancel_requested_at,
                   consumer.released_at,graph_run.status AS graph_run_status
              FROM workspace.v022_graph_work_item work
              JOIN workspace.v022_graph_work_consumer consumer
                ON consumer.graph_work_item_id=work.graph_work_item_id
               AND consumer.graph_run_id=:graph_run
              JOIN workspace.v022_graph_run graph_run
                ON graph_run.graph_run_id=consumer.graph_run_id
             WHERE work.graph_work_item_id=:item
             FOR UPDATE OF work
            """
        ),
        {"graph_run": context.graph_run_id, "item": context.graph_work_item_id},
    ).mappings().one_or_none()
    if (
        row is None
        or row["status"] != "running"
        or row["lease_owner"] != context.worker_key
        or row["fencing_token"] != context.fencing_token
        or row["lease_expires_at"] is None
        or row["lease_active"] is not True
        or row["cancel_requested_at"] is not None
        or row["released_at"] is not None
        or row["graph_run_status"] != "running"
    ):
        raise V022RuntimeContractError(
            "aggregation_work_fence_invalid",
            "Aggregation output cannot publish under a stale or cancelled fence",
        )


def _write_aggregation_manifest(
    connection: Connection,
    artifact_id: uuid.UUID,
    *,
    context: _AggregationWorkContext,
    prepared: _PreparedAggregationOutput,
) -> None:
    connection.execute(
        text(
            """
            INSERT INTO data.payload_object (
              payload_object_id,object_content_hash,storage_uri,byte_size,
              object_state,verification_status,verified_at
            ) VALUES (
              :id,:content_hash,:storage_uri,:byte_size,
              'published','verified',:verified_at
            ) ON CONFLICT (object_content_hash) DO NOTHING
            """
        ),
        {
            "id": prepared.payload_object_id,
            "content_hash": prepared.content_hash,
            "storage_uri": prepared.storage_uri,
            "byte_size": prepared.byte_size,
            "verified_at": datetime.now(UTC),
        },
    )
    object_row = connection.execute(
        text(
            """
            SELECT payload_object_id,storage_uri,byte_size,object_state,
                   verification_status,verified_at
              FROM data.payload_object WHERE object_content_hash=:content_hash
            """
        ),
        {"content_hash": prepared.content_hash},
    ).mappings().one()
    if (
        object_row["payload_object_id"] != prepared.payload_object_id
        or object_row["storage_uri"] != prepared.storage_uri
        or object_row["byte_size"] != prepared.byte_size
        or object_row["object_state"] != "published"
        or object_row["verification_status"] != "verified"
        or object_row["verified_at"] is None
    ):
        raise V022RuntimeDataError(
            "aggregation_output_object_conflict",
            "Content-addressed output Object identity is not reusable",
        )
    statistics = {
        "missing_count": prepared.missing_count,
        "finite_count": prepared.row_count - prepared.missing_count,
        "calculation_kind": "deterministic_aggregation",
    }
    connection.execute(
        text(
            """
            INSERT INTO data.payload_partition (
              payload_partition_id,payload_object_id,partition_descriptor_hash,
              byte_size,row_or_item_count,partition_key,coverage_document,statistics
            ) VALUES (
              :id,:object_id,:descriptor,:byte_size,:row_count,
              CAST(:partition_key AS jsonb),CAST(:coverage AS jsonb),
              CAST(:statistics AS jsonb)
            ) ON CONFLICT (partition_descriptor_hash) DO NOTHING
            """
        ),
        {
            "id": prepared.payload_partition_id,
            "object_id": prepared.payload_object_id,
            "descriptor": prepared.partition_descriptor_hash,
            "byte_size": prepared.byte_size,
            "row_count": prepared.row_count,
            "partition_key": _json(prepared.partition_key),
            "coverage": _json(prepared.coverage_document),
            "statistics": _json(statistics),
        },
    )
    partition_row = connection.execute(
        text(
            """
            SELECT payload_partition_id,payload_object_id,byte_size,
                   row_or_item_count,partition_key,coverage_document,statistics
              FROM data.payload_partition
             WHERE partition_descriptor_hash=:descriptor
            """
        ),
        {"descriptor": prepared.partition_descriptor_hash},
    ).mappings().one()
    if (
        partition_row["payload_partition_id"] != prepared.payload_partition_id
        or partition_row["payload_object_id"] != prepared.payload_object_id
        or partition_row["byte_size"] != prepared.byte_size
        or partition_row["row_or_item_count"] != prepared.row_count
        or partition_row["partition_key"] != prepared.partition_key
        or partition_row["coverage_document"] != prepared.coverage_document
        or partition_row["statistics"] != statistics
    ):
        raise V022RuntimeDataError(
            "aggregation_output_partition_conflict",
            "Content-addressed output Partition identity is not reusable",
        )
    connection.execute(
        text(
            """
            INSERT INTO data.payload_manifest (
              payload_manifest_id,artifact_id,payload_contract_version_id,
              physical_encoding_version_id,producer_artifact_id,
              producer_output_port_key,logical_payload_fingerprint,manifest_hash,
              partition_count,byte_size,row_or_item_count,coverage_document,
              retention_class,materialization_state
            ) VALUES (
              :id,:artifact,:contract,:encoding,:producer,:port,
              :logical,:manifest_hash,1,:byte_size,:row_count,
              CAST(:coverage AS jsonb),'research','materialized'
            )
            """
        ),
        {
            "id": prepared.payload_manifest_id,
            "artifact": artifact_id,
            "contract": context.output_payload_contract_version_id,
            "encoding": context.physical_encoding_version_id,
            "producer": context.aggregation_run_artifact_id,
            "port": FINAL_SIGNAL_OUTPUT_PORT,
            "logical": prepared.logical_payload_fingerprint,
            "manifest_hash": prepared.manifest_hash,
            "byte_size": prepared.byte_size,
            "row_count": prepared.row_count,
            "coverage": _json(prepared.coverage_document),
        },
    )
    connection.execute(
        text(
            """
            INSERT INTO data.payload_manifest_partition (
              payload_manifest_id,payload_partition_id,ordinal
            ) VALUES (:manifest,:partition,0)
            """
        ),
        {
            "manifest": prepared.payload_manifest_id,
            "partition": prepared.payload_partition_id,
        },
    )
    connection.execute(
        text(
            """
            INSERT INTO data.payload_quality_summary (
              payload_quality_summary_id,payload_manifest_id,quality_status,
              missing_count,invalid_count,coverage_ratio,quality_document
            ) VALUES (
              :id,:manifest,:status,:missing,0,:coverage,
              CAST(:document AS jsonb)
            )
            """
        ),
        {
            "id": uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"bird-v022:payload-quality:{prepared.manifest_hash}",
            ),
            "manifest": prepared.payload_manifest_id,
            "status": "warning" if prepared.missing_count else "passed",
            "missing": prepared.missing_count,
            "coverage": Decimal(prepared.row_count - prepared.missing_count)
            / Decimal(prepared.row_count),
            "document": _json(
                {
                    "policy": "final_signal_numeric_v1",
                    "cross_section_minimum_assets": 2,
                    "row_count": prepared.row_count,
                }
            ),
        },
    )
    connection.execute(
        text(
            """
            INSERT INTO aggregation.aggregation_run_output (
              aggregation_run_id,payload_manifest_id
            ) VALUES (:run,:manifest)
            """
        ),
        {"run": context.aggregation_run_id, "manifest": prepared.payload_manifest_id},
    )
    updated = connection.execute(
        text(
            """
            UPDATE aggregation.aggregation_run
               SET status='completed',completed_at=:completed_at
             WHERE aggregation_run_id=:run AND status='running'
            """
        ),
        {"run": context.aggregation_run_id, "completed_at": datetime.now(UTC)},
    )
    if updated.rowcount != 1:
        raise V022RuntimeContractError(
            "aggregation_run_completion_race",
            "Aggregation Run was not running at atomic output publication",
        )
    connection.execute(
        text(
            """
            INSERT INTO aggregation.aggregation_run_cache_entry (
              execution_fingerprint,aggregation_run_id,cache_state,
              eligibility_checked_at
            ) VALUES (:fingerprint,:run,'eligible',:checked_at)
            """
        ),
        {
            "fingerprint": context.execution_fingerprint,
            "run": context.aggregation_run_id,
            "checked_at": datetime.now(UTC),
        },
    )


def _verify_published_aggregation_output(
    connection: Connection,
    *,
    context: _AggregationWorkContext,
    artifact_id: uuid.UUID,
    prepared: _PreparedAggregationOutput,
) -> None:
    row = connection.execute(
        text(
            """
            SELECT artifact.status AS artifact_status,run.status AS run_status,
                   output.payload_manifest_id,manifest.artifact_id,
                   manifest.manifest_hash,manifest.materialization_state,
                   manifest.producer_artifact_id,manifest.payload_contract_version_id,
                   work.status AS work_status,work.lease_owner,work.lease_expires_at
              FROM aggregation.aggregation_run run
              JOIN aggregation.aggregation_run_output output
                ON output.aggregation_run_id=run.aggregation_run_id
              JOIN data.payload_manifest manifest
                ON manifest.payload_manifest_id=output.payload_manifest_id
              JOIN lineage.artifact artifact
                ON artifact.artifact_id=manifest.artifact_id
              JOIN workspace.v022_graph_work_item work
                ON work.graph_work_item_id=:work
             WHERE run.aggregation_run_id=:run
            """
        ),
        {"run": context.aggregation_run_id, "work": context.graph_work_item_id},
    ).mappings().one()
    if (
        row["artifact_status"] != "published"
        or row["run_status"] != "completed"
        or row["payload_manifest_id"] != prepared.payload_manifest_id
        or row["artifact_id"] != artifact_id
        or row["manifest_hash"] != prepared.manifest_hash
        or row["materialization_state"] != "materialized"
        or row["producer_artifact_id"] != context.aggregation_run_artifact_id
        or row["payload_contract_version_id"]
        != context.output_payload_contract_version_id
        or row["work_status"] != "completed"
        or row["lease_owner"] is not None
        or row["lease_expires_at"] is not None
    ):
        raise V022RuntimeDataError(
            "aggregation_output_publication_incomplete",
            "Atomic Aggregation output publication failed verification",
        )


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class _BoundConnection:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def begin(self) -> nullcontext[Connection]:
        return nullcontext(self._connection)
