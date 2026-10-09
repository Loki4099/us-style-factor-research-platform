"""Immutable v0.24 Factor Dataset revisions.

The generic market-data revision envelope is intentionally two-dimensional.  A
Factor value has one additional definition axis, so forcing it through the
market reader would either lose its primary key or create a second, implicit
identity.  This module implements the two Factor grains declared by the frozen
v0.24 data contract while retaining the common Dataset-revision publication
surface used by PostgreSQL.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from collections import OrderedDict
from collections.abc import Callable, MutableMapping
from datetime import date
from pathlib import Path
from threading import RLock
from typing import Literal, Self, cast

import pandas as pd
from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import StrictModel

FactorDatasetKey = Literal["factor_value_daily", "factor_context_value_daily"]
FactorDomain = FactorDatasetKey
FactorSubjectIdentity = Literal["security_sid", "factor_definition_id"]
FACTOR_SECURITY_BUCKET_COUNT = 8


class FactorDefinitionRevisionBinding(StrictModel):
    definition_id: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    expression_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    required_history_sessions: int = Field(ge=0)


class FactorRevisionPartition(StrictModel):
    partition_key: str = Field(min_length=1)
    domain: FactorDomain
    subject_identity: FactorSubjectIdentity
    time_axis: Literal["session_date"] = "session_date"
    availability_axis: Literal["known_at"] = "known_at"
    year: int = Field(ge=1900, le=2200)
    subject_bucket: int = Field(ge=0)
    subject_keys: tuple[str, ...] = Field(min_length=1)
    definition_ids: tuple[str, ...] = Field(min_length=1)
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    relative_object_path: str = Field(min_length=1)
    row_count: int = Field(ge=1)
    byte_count: int = Field(ge=1)
    coverage_start: date
    coverage_end: date
    source_fingerprints_by_subject: dict[str, tuple[str, ...]]

    @model_validator(mode="after")
    def validate_partition(self) -> Self:
        _validate_axes(self.domain, self.subject_identity)
        if self.coverage_start > self.coverage_end:
            raise ValueError("Factor partition coverage is reversed")
        if self.coverage_start.year != self.year or self.coverage_end.year != self.year:
            raise ValueError("Factor partition cannot cross a calendar year")
        if self.subject_keys != tuple(sorted(set(self.subject_keys))):
            raise ValueError("Factor partition subjects must be canonical")
        if self.definition_ids != tuple(sorted(set(self.definition_ids))):
            raise ValueError("Factor partition definitions must be canonical")
        if set(self.source_fingerprints_by_subject) != set(self.subject_keys):
            raise ValueError("Factor partition source identity does not cover its subjects")
        if any(
            values != tuple(sorted(set(values))) or not values
            for values in self.source_fingerprints_by_subject.values()
        ):
            raise ValueError("Factor partition source fingerprints must be canonical")
        expected_prefix = f"domain={self.domain}/year={self.year}"
        if self.domain == "factor_value_daily":
            expected = f"{expected_prefix}/security_bucket={self.subject_bucket:04d}"
        else:
            expected = expected_prefix
            if self.subject_bucket != 0:
                raise ValueError("Context Factor partitions do not have Security buckets")
        if self.partition_key != expected:
            raise ValueError("Factor partition key differs from its declared scope")
        relative = Path(self.relative_object_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("Factor partition object path must be contained")
        return self


class FactorDatasetRevisionManifest(StrictModel):
    schema_version: Literal["v0.24.factor_dataset_revision.v1"] = "v0.24.factor_dataset_revision.v1"
    dataset_key: FactorDatasetKey
    domain: FactorDomain
    subject_identity: FactorSubjectIdentity
    time_axis: Literal["session_date"] = "session_date"
    availability_axis: Literal["known_at"] = "known_at"
    generation_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_revision_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    cleaning_version_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    factor_registry_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    usage_profile: Literal["research_backtest", "production_current"]
    asset_pool_revision_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    data_binding_set_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    quality_gate_id: str = Field(pattern=r"^[0-9a-f-]{36}$")
    input_dataset_revision_ids: tuple[str, ...] = Field(min_length=1)
    definition_bindings: tuple[FactorDefinitionRevisionBinding, ...] = Field(min_length=1)
    materialization_start: date
    materialization_end: date
    maximum_relative_history_requirement: int = Field(ge=0)
    coverage_start: date
    coverage_end: date
    row_count: int = Field(ge=1)
    partitions: tuple[FactorRevisionPartition, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_manifest(self) -> Self:
        _validate_axes(self.domain, self.subject_identity)
        if self.dataset_key != self.domain:
            raise ValueError("Factor Dataset key and domain must agree")
        if self.materialization_start > self.materialization_end:
            raise ValueError("Factor materialization coverage is reversed")
        if not (
            self.materialization_start
            <= self.coverage_start
            <= self.coverage_end
            <= self.materialization_end
        ):
            raise ValueError("Factor revision coverage escaped materialization range")
        if self.input_dataset_revision_ids != tuple(sorted(set(self.input_dataset_revision_ids))):
            raise ValueError("Factor input Dataset revisions must be canonical")
        definition_ids = tuple(item.definition_id for item in self.definition_bindings)
        if definition_ids != tuple(sorted(set(definition_ids))):
            raise ValueError("Factor definition bindings must be canonical")
        keys = tuple(item.partition_key for item in self.partitions)
        if keys != tuple(sorted(set(keys))):
            raise ValueError("Factor revision partitions must be canonical")
        if self.row_count != sum(item.row_count for item in self.partitions):
            raise ValueError("Factor revision row count differs from its partitions")
        if self.coverage_start != min(item.coverage_start for item in self.partitions):
            raise ValueError("Factor revision start differs from its partitions")
        if self.coverage_end != max(item.coverage_end for item in self.partitions):
            raise ValueError("Factor revision end differs from its partitions")
        if any(
            item.domain != self.domain
            or item.subject_identity != self.subject_identity
            or not set(item.definition_ids).issubset(definition_ids)
            for item in self.partitions
        ):
            raise ValueError("Factor partition identity differs from its revision")
        return self

    @property
    def revision_fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


def publish_factor_partitions(
    *,
    object_root: Path,
    dataset_key: FactorDatasetKey,
    frame: pd.DataFrame,
    source_fingerprints: tuple[str, ...],
    security_bucket_count: int = FACTOR_SECURITY_BUCKET_COUNT,
    reused_partitions: tuple[FactorRevisionPartition, ...] = (),
) -> tuple[FactorRevisionPartition, ...]:
    """Write canonical long-form rows and return immutable partition metadata."""

    _validate_factor_frame(frame, dataset_key=dataset_key)
    if source_fingerprints != tuple(sorted(set(source_fingerprints))):
        raise ValueError("Factor source fingerprints must be canonical")
    if security_bucket_count < 1:
        raise ValueError("Factor Security bucket count must be positive")
    object_root.mkdir(parents=True, exist_ok=True)
    result = list(reused_partitions)
    reused_keys = {item.partition_key for item in reused_partitions}
    years = pd.DatetimeIndex(frame["session_date"]).year
    if dataset_key == "factor_value_daily":
        security_ids = tuple(sorted(set(frame["security_sid"].astype(str))))
        buckets = stable_factor_subject_buckets(security_ids, bucket_count=security_bucket_count)
        scopes = tuple(sorted(set(buckets.values())))
    else:
        buckets = {}
        scopes = (0,)
    for year in sorted(set(int(value) for value in years)):
        for bucket in scopes:
            key = f"domain={dataset_key}/year={year}"
            if dataset_key == "factor_value_daily":
                key += f"/security_bucket={bucket:04d}"
                members = tuple(item for item in sorted(buckets) if buckets[item] == bucket)
                selector = (years == year) & frame["security_sid"].astype(str).isin(members)
                subject_identity: FactorSubjectIdentity = "security_sid"
            else:
                selector = years == year
                subject_identity = "factor_definition_id"
            if key in reused_keys:
                continue
            payload = frame.loc[selector].copy()
            if payload.empty:
                continue
            sort_columns = [
                "factor_definition_id",
                *(["security_sid"] if dataset_key == "factor_value_daily" else []),
                "session_date",
            ]
            payload = payload.sort_values(sort_columns, kind="mergesort").reset_index(drop=True)
            subjects = tuple(sorted(set(payload[subject_identity].astype(str))))
            definitions = tuple(sorted(set(payload["factor_definition_id"].astype(str))))
            temporary = _temporary_parquet(payload, object_root)
            payload_hash = _file_sha256(temporary)
            path = object_root / payload_hash[:2] / f"{payload_hash}.parquet"
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists():
                if _file_sha256(path) != payload_hash:
                    raise ValueError("Factor content-addressed object is corrupt")
                temporary.unlink()
            else:
                os.replace(temporary, path)
            dates = pd.DatetimeIndex(payload["session_date"])
            result.append(
                FactorRevisionPartition(
                    partition_key=key,
                    domain=dataset_key,
                    subject_identity=subject_identity,
                    year=year,
                    subject_bucket=bucket,
                    subject_keys=subjects,
                    definition_ids=definitions,
                    payload_hash=payload_hash,
                    relative_object_path=path.relative_to(object_root).as_posix(),
                    row_count=len(payload),
                    byte_count=path.stat().st_size,
                    coverage_start=dates.min().date(),
                    coverage_end=dates.max().date(),
                    source_fingerprints_by_subject={
                        subject: source_fingerprints for subject in subjects
                    },
                )
            )
    return tuple(sorted(result, key=lambda item: item.partition_key))


def resolve_factor_revision(
    *,
    object_root: Path,
    manifest: FactorDatasetRevisionManifest,
    start: date | None = None,
    end: date | None = None,
    verifier: Callable[[Path, FactorRevisionPartition], None] | None = None,
    decoded_partitions: MutableMapping[tuple[str, str], pd.DataFrame] | None = None,
) -> pd.DataFrame:
    requested_start = start or manifest.coverage_start
    requested_end = end or manifest.coverage_end
    if requested_start < manifest.coverage_start or requested_end > manifest.coverage_end:
        raise ValueError("Factor read window escapes revision coverage")
    if requested_end < requested_start:
        raise ValueError("Factor read window is reversed")
    frames: list[pd.DataFrame] = []
    selected = tuple(
        item
        for item in manifest.partitions
        if item.coverage_start <= requested_end and item.coverage_end >= requested_start
    )
    for partition in selected:
        path = object_root / partition.relative_object_path
        if verifier is None:
            _verify_factor_object(path, partition)
        else:
            verifier(path, partition)
        cache_key = (str(path.resolve()), partition.payload_hash)
        payload = decoded_partitions.get(cache_key) if decoded_partitions is not None else None
        if payload is None:
            payload = pd.read_parquet(path)
            if len(payload) != partition.row_count:
                raise ValueError("Factor partition row count failed verification")
            _validate_factor_frame(payload, dataset_key=manifest.dataset_key)
            if decoded_partitions is not None:
                decoded_partitions[cache_key] = payload
        sessions = pd.to_datetime(payload["session_date"], errors="raise").dt.date
        local = payload.loc[(sessions >= requested_start) & (sessions <= requested_end)]
        if not local.empty:
            frames.append(local)
    if not frames:
        raise ValueError("Factor revision has no rows in the requested window")
    combined = pd.concat(frames, ignore_index=True)
    _validate_factor_frame(combined, dataset_key=manifest.dataset_key)
    if start is None and end is None and len(combined) != manifest.row_count:
        raise ValueError("Factor revision row count failed verification")
    sort_columns = list(_primary_key(manifest.dataset_key))
    return combined.sort_values(sort_columns, kind="mergesort").reset_index(drop=True)


def verify_factor_revision_objects(
    *,
    object_root: Path,
    manifest: FactorDatasetRevisionManifest,
    verifier: Callable[[Path, FactorRevisionPartition], None] | None = None,
) -> None:
    for partition in manifest.partitions:
        path = object_root / partition.relative_object_path
        if verifier is None:
            _verify_factor_object(path, partition)
        else:
            verifier(path, partition)


class FactorObjectVerifier:
    """Bounded stat-aware hash cache for immutable Factor Parquet objects."""

    def __init__(self, *, maximum_verified_objects: int = 2_048) -> None:
        if maximum_verified_objects < 1:
            raise ValueError("Verified Factor object cache must be positive")
        self._maximum_verified_objects = maximum_verified_objects
        self._verified: OrderedDict[tuple[str, int, int, str], None] = OrderedDict()
        self._lock = RLock()

    def verify(self, path: Path, partition: FactorRevisionPartition) -> None:
        if not path.is_file() or path.stat().st_size != partition.byte_count:
            raise ValueError(f"Factor partition failed verification: {partition.partition_key}")
        stat = path.stat()
        key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns, partition.payload_hash)
        with self._lock:
            if key in self._verified:
                self._verified.move_to_end(key)
                return
        if _file_sha256(path) != partition.payload_hash:
            raise ValueError(f"Factor partition failed verification: {partition.partition_key}")
        with self._lock:
            self._verified[key] = None
            self._verified.move_to_end(key)
            while len(self._verified) > self._maximum_verified_objects:
                self._verified.popitem(last=False)


def write_factor_manifest(path: Path, manifest: FactorDatasetRevisionManifest) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = manifest.model_dump_json(indent=2)
    if path.exists():
        existing = FactorDatasetRevisionManifest.model_validate_json(
            path.read_text(encoding="utf-8")
        )
        if existing != manifest:
            raise ValueError("Factor revision manifest identity collision")
        return
    temporary = path.with_suffix(f".{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(document, encoding="utf-8")
        try:
            # Atomic create-if-absent: another publisher must never be overwritten.
            os.link(temporary, path)
        except FileExistsError:
            existing = FactorDatasetRevisionManifest.model_validate_json(
                path.read_text(encoding="utf-8")
            )
            if existing != manifest:
                raise ValueError("Factor revision manifest identity collision") from None
    finally:
        temporary.unlink(missing_ok=True)


def load_factor_manifest(path: Path) -> FactorDatasetRevisionManifest:
    return FactorDatasetRevisionManifest.model_validate_json(path.read_text(encoding="utf-8"))


def _validate_axes(domain: FactorDomain, subject_identity: FactorSubjectIdentity) -> None:
    expected = "security_sid" if domain == "factor_value_daily" else "factor_definition_id"
    if subject_identity != expected:
        raise ValueError("Factor Dataset domain uses the wrong subject identity")


def _validate_factor_frame(frame: pd.DataFrame, *, dataset_key: FactorDatasetKey) -> None:
    required = {
        "factor_definition_id",
        "session_date",
        "value",
        "missing_reason",
        "known_at",
    }
    if dataset_key == "factor_value_daily":
        required.add("security_sid")
    if frame.empty or not required.issubset(frame.columns):
        raise ValueError("Factor frame is empty or omits its canonical fields")
    primary_key = list(_primary_key(dataset_key))
    if frame[primary_key].isna().any().any() or frame.duplicated(primary_key).any():
        raise ValueError("Factor frame primary key is null or duplicated")
    sessions = pd.to_datetime(frame["session_date"], errors="raise")
    if getattr(sessions.dt, "tz", None) is not None:
        sessions = sessions.dt.tz_localize(None)
    known = pd.to_datetime(frame["known_at"], utc=True, errors="raise")
    if known.isna().any():
        raise ValueError("Factor known_at must be timezone-aware and complete")
    values = pd.to_numeric(frame["value"], errors="coerce")
    present = values.notna()
    reasons = frame["missing_reason"].notna()
    if not (present ^ reasons).all():
        raise ValueError("Factor rows require exactly one of value or missing_reason")
    allowed = {
        "insufficient_history",
        "missing_input",
        "invalid_input",
        "not_computable",
        "quality_rejected",
    }
    observed = set(frame.loc[reasons, "missing_reason"].astype(str))
    if not observed.issubset(allowed):
        raise ValueError("Factor frame uses an undeclared missing reason")
    frame.loc[:, "session_date"] = sessions
    frame.loc[:, "known_at"] = known


def _primary_key(dataset_key: FactorDatasetKey) -> tuple[str, ...]:
    if dataset_key == "factor_value_daily":
        return ("factor_definition_id", "security_sid", "session_date")
    return ("factor_definition_id", "session_date")


def stable_factor_subject_buckets(
    subjects: tuple[str, ...], *, bucket_count: int = FACTOR_SECURITY_BUCKET_COUNT
) -> dict[str, int]:
    if not subjects or subjects != tuple(sorted(set(subjects))):
        raise ValueError("Factor bucket assignment requires canonical subjects")
    if bucket_count < 1:
        raise ValueError("Factor bucket count must be positive")
    return {
        subject: int(hashlib.sha256(subject.encode("utf-8")).hexdigest(), 16) % bucket_count
        for subject in subjects
    }


def factor_manifest_uses_bucket_policy(
    manifest: FactorDatasetRevisionManifest,
    *,
    bucket_count: int = FACTOR_SECURITY_BUCKET_COUNT,
) -> bool:
    if manifest.dataset_key == "factor_context_value_daily":
        return True
    subjects = tuple(
        sorted({subject for item in manifest.partitions for subject in item.subject_keys})
    )
    expected = stable_factor_subject_buckets(subjects, bucket_count=bucket_count)
    return all(
        expected[subject] == item.subject_bucket
        for item in manifest.partitions
        for subject in item.subject_keys
    )


def _verify_factor_object(path: Path, partition: FactorRevisionPartition) -> None:
    if (
        not path.is_file()
        or path.stat().st_size != partition.byte_count
        or _file_sha256(path) != partition.payload_hash
    ):
        raise ValueError(f"Factor partition failed verification: {partition.partition_key}")


def _temporary_parquet(frame: pd.DataFrame, root: Path) -> Path:
    handle, name = tempfile.mkstemp(prefix=".factor-", suffix=".parquet", dir=root)
    os.close(handle)
    path = Path(name)
    try:
        frame.to_parquet(path, index=False, compression="zstd")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_document(path: Path) -> dict[str, object]:
    """Small inspection helper used by audits without teaching them Factor internals."""

    return cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))


__all__ = [
    "FACTOR_SECURITY_BUCKET_COUNT",
    "FactorDatasetKey",
    "FactorDatasetRevisionManifest",
    "FactorDefinitionRevisionBinding",
    "FactorRevisionPartition",
    "FactorObjectVerifier",
    "load_factor_manifest",
    "manifest_document",
    "publish_factor_partitions",
    "resolve_factor_revision",
    "factor_manifest_uses_bucket_policy",
    "stable_factor_subject_buckets",
    "verify_factor_revision_objects",
    "write_factor_manifest",
]
