"""Pruned, verified reads for immutable v0.24 Dataset revisions."""

from __future__ import annotations

import hashlib
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from threading import RLock

import pandas as pd
from sqlalchemy import Engine, and_, select
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.engine import RowMapping

from style_rotation.data.revision.contracts import (
    DatasetRevisionManifest,
    DatasetRevisionPartition,
    load_dataset_revision_manifest,
)
from style_rotation.persistence.v024_schema import V024_METADATA

_DEFINITION = V024_METADATA.tables["data.dataset_definition"]
_ATTESTATION = V024_METADATA.tables["data.dataset_contract_attestation"]
_REVISION = V024_METADATA.tables["data.dataset_revision"]
_PARTITION = V024_METADATA.tables["data.dataset_revision_partition"]
_LOCATOR = V024_METADATA.tables["data.dataset_object_locator"]


@dataclass(frozen=True, slots=True)
class DatasetReadRequest:
    start: date | None = None
    end: date | None = None
    as_of: date | None = None
    subject_keys: tuple[str, ...] = ()
    columns: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        if self.start is not None and self.end is not None and self.end < self.start:
            raise ValueError("Dataset read window is reversed")
        if tuple(sorted(set(self.subject_keys))) != self.subject_keys:
            raise ValueError("Dataset read subjects must be sorted and unique")
        if any(not item or item != item.strip() for item in self.subject_keys):
            raise ValueError("Dataset read subjects must be canonical nonempty strings")
        if self.columns is not None:
            if not self.columns or len(set(self.columns)) != len(self.columns):
                raise ValueError("Dataset read projection must contain unique columns")
            if any(not item or item != item.strip() for item in self.columns):
                raise ValueError("Dataset read projection contains an invalid column")


@dataclass(frozen=True, slots=True)
class DatasetReadPlan:
    revision_fingerprint: str
    partition_keys: tuple[str, ...]
    requested_start: date
    requested_end: date
    subject_keys: tuple[str, ...]
    columns: tuple[str, ...] | None
    total_partition_count: int
    planned_byte_count: int


@dataclass(frozen=True, slots=True)
class DatasetReadResult:
    frame: pd.DataFrame
    plan: DatasetReadPlan
    verified_object_count: int


@dataclass(frozen=True, slots=True)
class _DatasetLocation:
    manifest_path: Path
    object_root: Path
    manifest_hash: str


class DatasetRevisionReader:
    """Use PostgreSQL to prune metadata and Parquet to read only required rows."""

    def __init__(
        self,
        engine: Engine,
        *,
        data_contract_sha256: str,
        maximum_verified_objects: int = 512,
        maximum_payload_bytes: int = 0,
    ) -> None:
        if maximum_verified_objects < 1:
            raise ValueError("Verified object cache must be positive")
        _require_sha256(data_contract_sha256, label="Data Contract component")
        self._engine = engine
        self._data_contract_sha256 = data_contract_sha256
        self._maximum_verified_objects = maximum_verified_objects
        self._verified_objects: OrderedDict[tuple[str, int, int, str], None] = OrderedDict()
        self._manifest_cache: dict[tuple[uuid.UUID, str, str], DatasetRevisionManifest] = {}
        self._lock = RLock()
        self._maximum_payload_bytes = maximum_payload_bytes
        self._payload_bytes = 0
        self._payloads = OrderedDict()
        self._validated_payloads = OrderedDict()

    def verify_location(
        self, *, dataset_revision_id: uuid.UUID, revision_fingerprint: str, data_root: Path
    ) -> None:
        """Check registered manifest identity and availability before configuration use."""
        self._resolve_location(
            dataset_revision_id=dataset_revision_id,
            revision_fingerprint=revision_fingerprint,
            data_root=data_root,
        )

    def read(
        self,
        *,
        dataset_revision_id: uuid.UUID,
        revision_fingerprint: str,
        data_root: Path,
        request: DatasetReadRequest | None = None,
    ) -> DatasetReadResult:
        read_request = request or DatasetReadRequest()
        location = self._resolve_location(
            dataset_revision_id=dataset_revision_id,
            revision_fingerprint=revision_fingerprint,
            data_root=data_root,
        )
        cache_key = (dataset_revision_id, revision_fingerprint, location.manifest_hash)
        with self._lock:
            manifest = self._manifest_cache.get(cache_key)
        if manifest is None:
            manifest = load_dataset_revision_manifest(location.manifest_path)
            if manifest.revision_fingerprint != revision_fingerprint:
                raise ValueError("Dataset locator manifest differs from PostgreSQL revision")
            with self._lock:
                self._manifest_cache[cache_key] = manifest
        plan = _plan_dataset_revision_read(manifest, read_request, revision_fingerprint)
        database_keys = self._database_partition_keys(
            dataset_revision_id=dataset_revision_id,
            manifest=manifest,
            plan=plan,
        )
        if database_keys != plan.partition_keys:
            raise ValueError("Dataset partition plan differs between PostgreSQL and manifest")
        return read_dataset_revision(
            object_root=location.object_root,
            manifest=manifest,
            request=read_request,
            plan=plan,
            verifier=self._verify_object,
            payload_reader=(
                lambda path, partition, manifest, projection: self._read_payload(
                    path, partition, manifest, projection, read_request.subject_keys
                )
            )
            if self._maximum_payload_bytes
            else None,
        )

    def verify_slice(self, *, dataset_revision_id, revision_fingerprint, data_root, request):
        """Recheck immutable cached-derived inputs without decoding the same Parquet rows."""
        location = self._resolve_location(
            dataset_revision_id=dataset_revision_id,
            revision_fingerprint=revision_fingerprint,
            data_root=data_root,
        )
        key = (dataset_revision_id, revision_fingerprint, location.manifest_hash)
        with self._lock:
            manifest = self._manifest_cache.get(key)
        if manifest is None:
            manifest = load_dataset_revision_manifest(location.manifest_path)
            if manifest.revision_fingerprint != revision_fingerprint:
                raise ValueError("Dataset locator manifest differs from PostgreSQL revision")
            with self._lock:
                self._manifest_cache[key] = manifest
        plan = _plan_dataset_revision_read(manifest, request, revision_fingerprint)
        if (
            self._database_partition_keys(
                dataset_revision_id=dataset_revision_id, manifest=manifest, plan=plan
            )
            != plan.partition_keys
        ):
            raise ValueError("Dataset partition plan differs between PostgreSQL and manifest")
        selected = set(plan.partition_keys)
        for partition in manifest.partitions:
            if partition.partition_key in selected:
                self._verify_object(
                    _confined_path(location.object_root.resolve(), partition.relative_object_path),
                    partition,
                )

    def _read_payload(self, path, partition, manifest, projection, subject_keys=()):
        # Caller verifies the file first. Stat and content identity prevent reuse
        # after modification; cache is bounded and never changes frozen references.
        from style_rotation.runtime.integrity import file_identity

        key = (
            str(path),
            file_identity(path),
            partition.payload_hash,
            tuple(projection or ()),
            manifest.subject_identity,
            manifest.time_axis,
            partition.row_count,
            partition.subject_keys,
            partition.year,
        )
        validation_key = key
        key = (*key, tuple(subject_keys))
        with self._lock:
            cached = self._payloads.get(key)
            if cached is not None:
                self._payloads.move_to_end(key)
                return cached[0]
        with self._lock:
            axes_verified = validation_key in self._validated_payloads
            if axes_verified:
                self._validated_payloads.move_to_end(validation_key)
        if subject_keys and axes_verified:
            # Whole-partition axes were validated against this exact manifest and
            # file identity. The caller still verifies bytes before every read.
            # Push down the subject predicate instead of decoding every asset
            # again after the bounded payload cache evicts a shared partition.
            payload = pd.read_parquet(
                path,
                columns=list(projection) if projection else None,
                filters=[(manifest.subject_identity, "in", list(subject_keys))],
            )
            value = (
                payload,
                pd.DatetimeIndex(pd.to_datetime(payload[manifest.time_axis])),
                payload[manifest.subject_identity].astype(str),
            )
        else:
            value = _read_validated_payload(path, partition, manifest, projection)
            with self._lock:
                self._validated_payloads[validation_key] = None
                while len(self._validated_payloads) > self._maximum_verified_objects:
                    self._validated_payloads.popitem(last=False)
        if subject_keys:
            payload, times, subjects = value
            selected = subjects.isin(subject_keys)
            value = (payload.loc[selected].copy(), times[selected], subjects.loc[selected].copy())
        size = int(value[0].memory_usage(deep=True).sum()) + int(value[2].memory_usage(deep=True))
        if size <= self._maximum_payload_bytes:
            with self._lock:
                # Concurrent reads can have populated the same immutable object.
                previous = self._payloads.pop(key, None)
                if previous is not None:
                    self._payload_bytes -= previous[1]
                self._payloads[key] = (value, size)
                self._payload_bytes += size
                while self._payload_bytes > self._maximum_payload_bytes:
                    _, (_, removed) = self._payloads.popitem(last=False)
                    self._payload_bytes -= removed
        return value

    def _resolve_location(
        self,
        *,
        dataset_revision_id: uuid.UUID,
        revision_fingerprint: str,
        data_root: Path,
    ) -> _DatasetLocation:
        root = data_root.resolve()
        if self._engine.dialect.name == "postgresql":
            from sqlalchemy import text

            with self._engine.connect() as c:
                if c.scalar(text("SELECT to_regclass('data.dataset_retirement')")) and c.scalar(
                    text(
                        "SELECT EXISTS(SELECT 1 FROM data.dataset_retirement WHERE dataset_revision_id=:r)"
                    ),
                    dict(r=dataset_revision_id),
                ):
                    raise LookupError("dataset_retired_to_lake_explicit_replay_required")
        with self._engine.connect() as connection:
            identity = (
                connection.execute(
                    select(
                        _REVISION.c.dataset_revision_id,
                        _REVISION.c.revision_fingerprint,
                        _REVISION.c.dataset_key,
                        _DEFINITION.c.definition_fingerprint,
                        _ATTESTATION.c.dataset_definition_fingerprint,
                    )
                    .join(_DEFINITION, _DEFINITION.c.dataset_key == _REVISION.c.dataset_key)
                    .join(
                        _ATTESTATION,
                        and_(
                            _ATTESTATION.c.dataset_key == _DEFINITION.c.dataset_key,
                            _ATTESTATION.c.data_contract_sha256 == self._data_contract_sha256,
                        ),
                    )
                    .where(_REVISION.c.dataset_revision_id == dataset_revision_id)
                )
                .mappings()
                .one_or_none()
            )
            locator_row = (
                connection.execute(
                    select(_LOCATOR).where(_LOCATOR.c.dataset_revision_id == dataset_revision_id)
                )
                .mappings()
                .one_or_none()
            )
        locator: dict[str, object] | None = None if locator_row is None else dict(locator_row)
        if identity is None:
            raise LookupError(
                "Dataset revision is absent or lacks current Data Contract attestation"
            )
        if (
            identity["revision_fingerprint"] != revision_fingerprint
            or identity["definition_fingerprint"] != identity["dataset_definition_fingerprint"]
        ):
            raise ValueError("Dataset revision or contract attestation identity differs")
        if locator is None:
            raise LookupError("dataset_locator_missing_explicit_publication_required")
        if (
            locator["revision_fingerprint"] != revision_fingerprint
            or locator["storage_backend"] != "local_filesystem"
        ):
            raise ValueError("Dataset object locator identity differs")
        manifest_path = _confined_path(root, str(locator["manifest_uri"]))
        object_root = _confined_path(root, str(locator["object_root_uri"]))
        manifest_hash = str(locator["manifest_hash"])
        _verify_file(manifest_path, expected_hash=manifest_hash)
        if not object_root.is_dir():
            raise ValueError("Dataset object root is missing")
        return _DatasetLocation(
            manifest_path=manifest_path,
            object_root=object_root,
            manifest_hash=manifest_hash,
        )

    def _database_partition_keys(
        self,
        *,
        dataset_revision_id: uuid.UUID,
        manifest: DatasetRevisionManifest,
        plan: DatasetReadPlan,
    ) -> tuple[str, ...]:
        query = select(_PARTITION).where(
            and_(
                _PARTITION.c.dataset_revision_id == dataset_revision_id,
                _PARTITION.c.coverage_start <= plan.requested_end,
                _PARTITION.c.coverage_end >= plan.requested_start,
            )
        )
        if plan.subject_keys:
            query = query.where(
                _PARTITION.c.subject_scope["subject_keys"].has_any(array(list(plan.subject_keys)))
            )
        with self._engine.connect() as connection:
            candidates = tuple(connection.execute(query).mappings())
        by_key = {item.partition_key: item for item in manifest.partitions}
        result: list[str] = []
        requested_subjects = set(plan.subject_keys)
        for row in candidates:
            subject_scope = row["subject_scope"]
            if not isinstance(subject_scope, dict):
                raise ValueError("Dataset partition subject scope is malformed")
            subjects = tuple(str(item) for item in subject_scope.get("subject_keys", ()))
            if requested_subjects and requested_subjects.isdisjoint(subjects):
                continue
            key = str(row["partition_key"])
            partition = by_key.get(key)
            if partition is None or not _partition_metadata_matches(row, partition):
                raise ValueError("Dataset partition metadata differs from its manifest")
            result.append(key)
        return tuple(sorted(result))

    def _verify_object(self, path: Path, partition: DatasetRevisionPartition) -> None:
        from style_rotation.runtime.integrity import FILES

        try:
            FILES.verify(path, partition.payload_hash, size=partition.byte_count)
        except ValueError as error:
            if str(error) == "evidence_object_size_differs":
                raise ValueError("Dataset revision object size differs") from error
            if str(error) == "evidence_hash_differs":
                raise ValueError("Dataset revision object hash differs") from error
            raise


def plan_dataset_revision_read(
    manifest: DatasetRevisionManifest,
    request: DatasetReadRequest,
) -> DatasetReadPlan:
    return _plan_dataset_revision_read(manifest, request, manifest.revision_fingerprint)


def _plan_dataset_revision_read(manifest, request, verified_fingerprint):
    # Private reader manifests were hash-checked against PostgreSQL on load.
    # Do not serialize the full market manifest again for each individual asset.
    # The public planner still fingerprints caller-owned mutable nested payloads.
    start = request.start or manifest.coverage_start
    end = request.end or manifest.coverage_end
    if start < manifest.coverage_start or end > manifest.coverage_end:
        raise ValueError("Dataset read window escapes the immutable revision coverage")
    if end < start:
        raise ValueError("Dataset read window is reversed")
    known_subjects = {
        subject for partition in manifest.partitions for subject in partition.subject_keys
    }
    unknown_subjects = set(request.subject_keys) - known_subjects
    if unknown_subjects:
        raise LookupError(f"Dataset read contains unknown subjects: {sorted(unknown_subjects)}")
    requested_subjects = set(request.subject_keys)
    selected = tuple(
        partition
        for partition in manifest.partitions
        if partition.coverage_start <= end
        and partition.coverage_end >= start
        and (not requested_subjects or not requested_subjects.isdisjoint(partition.subject_keys))
    )
    return DatasetReadPlan(
        revision_fingerprint=verified_fingerprint,
        partition_keys=tuple(item.partition_key for item in selected),
        requested_start=start,
        requested_end=end,
        subject_keys=request.subject_keys,
        columns=request.columns,
        total_partition_count=len(manifest.partitions),
        planned_byte_count=sum(item.byte_count for item in selected),
    )


def _read_validated_payload(path, partition, manifest, projection):
    payload = pd.read_parquet(path, columns=list(projection) if projection else None)
    required = {manifest.subject_identity, manifest.time_axis}
    if not required.issubset(payload.columns):
        raise ValueError("Dataset revision partition is missing its declared axes")
    if len(payload) != partition.row_count:
        raise ValueError("Dataset revision partition row count differs")
    payload_subjects = tuple(sorted(set(payload[manifest.subject_identity].astype(str).unique())))
    if payload_subjects != partition.subject_keys:
        raise ValueError("Dataset revision partition subject scope differs")
    times = pd.DatetimeIndex(pd.to_datetime(payload[manifest.time_axis], errors="raise"))
    if set(times.year.unique()) != {partition.year}:
        raise ValueError("Dataset revision partition year scope differs")
    return payload, times, payload[manifest.subject_identity].astype(str)


def read_dataset_revision(
    *,
    object_root: Path,
    manifest: DatasetRevisionManifest,
    request: DatasetReadRequest,
    plan: DatasetReadPlan | None = None,
    verifier: Callable[[Path, DatasetRevisionPartition], None] | None = None,
    payload_reader=None,
) -> DatasetReadResult:
    resolved_plan = plan or plan_dataset_revision_read(manifest, request)
    by_key = {item.partition_key: item for item in manifest.partitions}
    projection = _projection(manifest, request.columns)
    frames: list[pd.DataFrame] = []
    verified = 0
    for key in resolved_plan.partition_keys:
        partition = by_key[key]
        path = _confined_path(object_root.resolve(), partition.relative_object_path)
        if verifier is None:
            if not path.is_file() or path.stat().st_size != partition.byte_count:
                raise ValueError(f"Dataset revision object size differs: {partition.partition_key}")
            if _file_sha256(path) != partition.payload_hash:
                raise ValueError(f"Dataset revision object hash differs: {partition.partition_key}")
        else:
            verifier(path, partition)
        verified += 1
        payload, times, subjects = (payload_reader or _read_validated_payload)(
            path, partition, manifest, projection
        )
        selector = (times >= pd.Timestamp(resolved_plan.requested_start)) & (
            times <= pd.Timestamp(resolved_plan.requested_end)
        )
        if request.subject_keys:
            selector &= subjects.isin(request.subject_keys)
        if request.as_of is not None:
            cutoff_axis = manifest.availability_axis or manifest.time_axis
            if cutoff_axis not in payload.columns:
                raise ValueError("Dataset revision is missing its availability cutoff axis")
            cutoff = pd.to_datetime(payload[cutoff_axis], errors="raise")
            selector &= cutoff <= pd.Timestamp(request.as_of)
        payload = payload.loc[selector]
        if not payload.empty:
            observed_times = pd.to_datetime(payload[manifest.time_axis], errors="raise").dt.date
            if (
                observed_times.min() < partition.coverage_start
                or observed_times.max() > partition.coverage_end
            ):
                raise ValueError("Dataset revision partition time scope differs")
            frames.append(payload)
    if not frames:
        return DatasetReadResult(
            frame=pd.DataFrame(columns=list(projection or ())),
            plan=resolved_plan,
            verified_object_count=verified,
        )
    frame = pd.concat(frames, ignore_index=True)
    frame[manifest.time_axis] = pd.to_datetime(frame[manifest.time_axis], errors="raise")
    if manifest.availability_axis is not None and manifest.availability_axis in frame.columns:
        frame[manifest.availability_axis] = pd.to_datetime(
            frame[manifest.availability_axis], errors="raise"
        )
    key_columns = [manifest.subject_identity, manifest.time_axis]
    if frame.duplicated(key_columns).any():
        raise ValueError("Resolved Dataset slice contains duplicate rows")
    frame = frame.sort_values(key_columns, kind="mergesort").reset_index(drop=True)
    return DatasetReadResult(
        frame=frame,
        plan=resolved_plan,
        verified_object_count=verified,
    )


def _projection(
    manifest: DatasetRevisionManifest,
    columns: tuple[str, ...] | None,
) -> tuple[str, ...] | None:
    if columns is None:
        return None
    required: tuple[str, ...] = (manifest.subject_identity, manifest.time_axis)
    if manifest.availability_axis is not None:
        required += (manifest.availability_axis,)
    return tuple(dict.fromkeys((*required, *columns)))


def _partition_metadata_matches(
    row: RowMapping,
    partition: DatasetRevisionPartition,
) -> bool:
    return bool(
        row["payload_hash"] == partition.payload_hash
        and row["object_uri"] == partition.relative_object_path
        and int(row["byte_count"]) == partition.byte_count
        and int(row["row_count"]) == partition.row_count
        and row["coverage_start"] == partition.coverage_start
        and row["coverage_end"] == partition.coverage_end
    )


def _confined_path(root: Path, relative_value: str) -> Path:
    relative = Path(relative_value)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Dataset storage path must be relative and confined")
    resolved = (root / relative).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("Dataset storage path escapes its configured root")
    return resolved


def _verify_file(path: Path, *, expected_hash: str) -> None:
    from style_rotation.runtime.integrity import FILES

    if not path.is_file():
        raise ValueError("dataset_manifest_missing")
    FILES.verify(path, expected_hash)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_sha256(value: str, *, label: str) -> None:
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise ValueError(f"{label} hash must be a lowercase SHA-256 value")


__all__ = [
    "DatasetReadPlan",
    "DatasetReadRequest",
    "DatasetReadResult",
    "DatasetRevisionReader",
    "plan_dataset_revision_read",
    "read_dataset_revision",
]
