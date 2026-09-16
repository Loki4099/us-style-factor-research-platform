"""Pruned, verified reads for immutable v0.24 Dataset revisions."""

from __future__ import annotations

import hashlib
import uuid
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from threading import RLock

import pandas as pd
from sqlalchemy import Engine, and_, insert, select
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.engine import RowMapping

from style_rotation.core.canonical import sha256_hexdigest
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

    def verify_location(
        self, *, dataset_revision_id: uuid.UUID, revision_fingerprint: str, data_root: Path
    ) -> None:
        """Check registered manifest identity and availability before configuration use."""
        self._resolve_location(
            dataset_revision_id=dataset_revision_id,
            revision_fingerprint=revision_fingerprint, data_root=data_root,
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
        plan = plan_dataset_revision_read(manifest, read_request)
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
        )

    def _resolve_location(
        self,
        *,
        dataset_revision_id: uuid.UUID,
        revision_fingerprint: str,
        data_root: Path,
    ) -> _DatasetLocation:
        root = data_root.resolve()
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
                            _ATTESTATION.c.data_contract_sha256
                            == self._data_contract_sha256,
                        ),
                    )
                    .where(_REVISION.c.dataset_revision_id == dataset_revision_id)
                )
                .mappings()
                .one_or_none()
            )
            locator_row = (
                connection.execute(
                    select(_LOCATOR).where(
                        _LOCATOR.c.dataset_revision_id == dataset_revision_id
                    )
                )
                .mappings()
                .one_or_none()
            )
        locator: dict[str, object] | None = (
            None if locator_row is None else dict(locator_row)
        )
        if identity is None:
            raise LookupError(
                "Dataset revision is absent or lacks current Data Contract attestation"
            )
        if (
            identity["revision_fingerprint"] != revision_fingerprint
            or identity["definition_fingerprint"]
            != identity["dataset_definition_fingerprint"]
        ):
            raise ValueError("Dataset revision or contract attestation identity differs")
        if locator is None:
            locator = self._discover_and_register_location(
                dataset_revision_id=dataset_revision_id,
                revision_fingerprint=revision_fingerprint,
                data_root=root,
            )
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

    def _discover_and_register_location(
        self,
        *,
        dataset_revision_id: uuid.UUID,
        revision_fingerprint: str,
        data_root: Path,
    ) -> dict[str, object]:
        matches = tuple(
            path.resolve()
            for path in data_root.rglob(f"{revision_fingerprint}.json")
            if path.parent.name == "manifests"
        )
        if len(matches) != 1:
            raise LookupError(
                "Dataset manifest must resolve exactly once before locator registration"
            )
        manifest_path = matches[0]
        manifest = load_dataset_revision_manifest(manifest_path)
        if manifest.revision_fingerprint != revision_fingerprint:
            raise ValueError("Discovered Dataset manifest identity differs")
        object_root = (manifest_path.parent.parent / "objects").resolve()
        if not object_root.is_relative_to(data_root) or not object_root.is_dir():
            raise ValueError("Discovered Dataset object root escapes or is missing")
        manifest_hash = _file_sha256(manifest_path)
        document = {
            "dataset_revision_id": dataset_revision_id,
            "revision_fingerprint": revision_fingerprint,
            "storage_backend": "local_filesystem",
            "manifest_uri": manifest_path.relative_to(data_root).as_posix(),
            "manifest_hash": manifest_hash,
            "object_root_uri": object_root.relative_to(data_root).as_posix(),
        }
        row = {
            **document,
            "locator_fingerprint": sha256_hexdigest(document),
            "registered_at": datetime.now(UTC),
        }
        with self._engine.begin() as connection:
            existing = (
                connection.execute(
                    select(_LOCATOR).where(
                        _LOCATOR.c.dataset_revision_id == dataset_revision_id
                    )
                )
                .mappings()
                .one_or_none()
            )
            if existing is None:
                connection.execute(insert(_LOCATOR).values(**row))
                return row
            return dict(existing)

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
                _PARTITION.c.subject_scope["subject_keys"].has_any(
                    array(list(plan.subject_keys))
                )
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
        if not path.is_file() or path.stat().st_size != partition.byte_count:
            raise ValueError(f"Dataset revision object size differs: {partition.partition_key}")
        stat = path.stat()
        key = (str(path), stat.st_size, stat.st_mtime_ns, partition.payload_hash)
        with self._lock:
            if key in self._verified_objects:
                self._verified_objects.move_to_end(key)
                return
        if _file_sha256(path) != partition.payload_hash:
            raise ValueError(f"Dataset revision object hash differs: {partition.partition_key}")
        with self._lock:
            self._verified_objects[key] = None
            self._verified_objects.move_to_end(key)
            while len(self._verified_objects) > self._maximum_verified_objects:
                self._verified_objects.popitem(last=False)


def plan_dataset_revision_read(
    manifest: DatasetRevisionManifest,
    request: DatasetReadRequest,
) -> DatasetReadPlan:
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
        and (
            not requested_subjects
            or not requested_subjects.isdisjoint(partition.subject_keys)
        )
    )
    return DatasetReadPlan(
        revision_fingerprint=manifest.revision_fingerprint,
        partition_keys=tuple(item.partition_key for item in selected),
        requested_start=start,
        requested_end=end,
        subject_keys=request.subject_keys,
        columns=request.columns,
        total_partition_count=len(manifest.partitions),
        planned_byte_count=sum(item.byte_count for item in selected),
    )


def read_dataset_revision(
    *,
    object_root: Path,
    manifest: DatasetRevisionManifest,
    request: DatasetReadRequest,
    plan: DatasetReadPlan | None = None,
    verifier: Callable[[Path, DatasetRevisionPartition], None] | None = None,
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
        payload = pd.read_parquet(path, columns=list(projection) if projection else None)
        required = {manifest.subject_identity, manifest.time_axis}
        if not required.issubset(payload.columns):
            raise ValueError("Dataset revision partition is missing its declared axes")
        if len(payload) != partition.row_count:
            raise ValueError("Dataset revision partition row count differs")
        payload_subjects = tuple(sorted(set(payload[manifest.subject_identity].astype(str))))
        if payload_subjects != partition.subject_keys:
            raise ValueError("Dataset revision partition subject scope differs")
        times = pd.DatetimeIndex(pd.to_datetime(payload[manifest.time_axis], errors="raise"))
        if set(times.year) != {partition.year}:
            raise ValueError("Dataset revision partition year scope differs")
        selector = (times >= pd.Timestamp(resolved_plan.requested_start)) & (
            times <= pd.Timestamp(resolved_plan.requested_end)
        )
        if request.subject_keys:
            selector &= payload[manifest.subject_identity].astype(str).isin(request.subject_keys)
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
    if not path.is_file():
        raise ValueError("dataset_manifest_missing")
    if _file_sha256(path) != expected_hash:
        raise ValueError("Dataset manifest failed content verification")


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
