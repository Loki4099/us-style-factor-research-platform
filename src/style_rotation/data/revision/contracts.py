from __future__ import annotations

import hashlib
import math
import os
import tempfile
import uuid
from datetime import date
from pathlib import Path
from typing import Literal, Self

import pandas as pd
from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import StrictModel

RevisionDomain = Literal[
    "market_daily_bar",
    "reference_market_daily",
    "reference_rate_observation",
    "calendar_session",
]
SubjectIdentity = Literal["listing_sid", "series_key", "calendar_key"]
TimeAxis = Literal["session_date", "observation_date"]
AvailabilityAxis = Literal["available_date"] | None

_DOMAIN_AXES: dict[
    RevisionDomain,
    tuple[SubjectIdentity, TimeAxis, AvailabilityAxis],
] = {
    "market_daily_bar": ("listing_sid", "session_date", None),
    "reference_market_daily": ("series_key", "session_date", None),
    "reference_rate_observation": (
        "series_key",
        "observation_date",
        "available_date",
    ),
    "calendar_session": ("calendar_key", "session_date", None),
}


class DatasetRevisionPartition(StrictModel):
    partition_key: str
    domain: RevisionDomain
    subject_identity: SubjectIdentity
    time_axis: TimeAxis
    availability_axis: AvailabilityAxis = None
    year: int = Field(ge=1900, le=2200)
    subject_bucket: int = Field(ge=0)
    subject_keys: tuple[str, ...]
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    relative_object_path: str
    row_count: int = Field(ge=1)
    byte_count: int = Field(ge=1)
    coverage_start: date
    coverage_end: date
    source_fingerprints_by_subject: dict[str, tuple[str, ...]]

    @model_validator(mode="after")
    def validate_partition(self) -> Self:
        _validate_domain_axes(
            domain=self.domain,
            subject_identity=self.subject_identity,
            time_axis=self.time_axis,
            availability_axis=self.availability_axis,
        )
        if self.coverage_start > self.coverage_end:
            raise ValueError("revision partition coverage is reversed")
        if self.coverage_start.year != self.year or self.coverage_end.year != self.year:
            raise ValueError("revision partition coverage must stay within its year")
        normalized_subjects = tuple(
            sorted(
                _canonical_subject_key(value, subject_identity=self.subject_identity)
                for value in self.subject_keys
            )
        )
        if not normalized_subjects or normalized_subjects != self.subject_keys:
            raise ValueError("revision partition requires sorted unique canonical subjects")
        if len(set(normalized_subjects)) != len(normalized_subjects):
            raise ValueError("revision partition subject keys must be unique")
        normalized_sources = _validated_source_identities(
            self.source_fingerprints_by_subject,
            expected_subject_keys=self.subject_keys,
            subject_identity=self.subject_identity,
        )
        if normalized_sources != self.source_fingerprints_by_subject:
            raise ValueError("revision partition source fingerprints must be canonical")
        expected_key = (
            f"domain={self.domain}/year={self.year}/"
            f"subject_bucket={self.subject_bucket:04d}"
        )
        if self.partition_key != expected_key:
            raise ValueError("revision partition key does not match its declared scope")
        relative = Path(self.relative_object_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("revision partition object path must be relative and contained")
        return self


class DatasetRevisionManifest(StrictModel):
    schema_version: Literal["v0.24.dataset_revision_manifest.v1"] = (
        "v0.24.dataset_revision_manifest.v1"
    )
    dataset_key: str = Field(pattern=r"^[A-Za-z0-9_.:-]+$")
    domain: RevisionDomain
    subject_identity: SubjectIdentity
    time_axis: TimeAxis
    availability_axis: AvailabilityAxis = None
    generation_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_revision_fingerprint: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    cleaning_version_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    coverage_start: date
    coverage_end: date
    row_count: int = Field(ge=1)
    partitions: tuple[DatasetRevisionPartition, ...]

    @model_validator(mode="after")
    def validate_manifest(self) -> Self:
        _validate_domain_axes(
            domain=self.domain,
            subject_identity=self.subject_identity,
            time_axis=self.time_axis,
            availability_axis=self.availability_axis,
        )
        if self.coverage_start > self.coverage_end:
            raise ValueError("dataset revision coverage is reversed")
        if not self.partitions:
            raise ValueError("dataset revision requires at least one partition")
        keys = tuple(item.partition_key for item in self.partitions)
        if keys != tuple(sorted(keys)) or len(set(keys)) != len(keys):
            raise ValueError("dataset revision partition keys must be sorted and unique")
        for item in self.partitions:
            if (
                item.domain,
                item.subject_identity,
                item.time_axis,
                item.availability_axis,
            ) != (
                self.domain,
                self.subject_identity,
                self.time_axis,
                self.availability_axis,
            ):
                raise ValueError("dataset revision partition axes do not match the manifest")
        if self.row_count != sum(item.row_count for item in self.partitions):
            raise ValueError("dataset revision row count does not match partitions")
        if self.coverage_start != min(item.coverage_start for item in self.partitions):
            raise ValueError("dataset revision coverage start does not match partitions")
        if self.coverage_end != max(item.coverage_end for item in self.partitions):
            raise ValueError("dataset revision coverage end does not match partitions")
        subject_buckets: dict[str, int] = {}
        observed_year_subjects: set[tuple[int, str]] = set()
        for item in self.partitions:
            for subject_key in item.subject_keys:
                previous = subject_buckets.setdefault(subject_key, item.subject_bucket)
                if previous != item.subject_bucket:
                    raise ValueError("one subject cannot move between revision buckets")
                year_subject = (item.year, subject_key)
                if year_subject in observed_year_subjects:
                    raise ValueError("one subject/year cannot occur in multiple partitions")
                observed_year_subjects.add(year_subject)
        return self

    @property
    def revision_fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


def stable_subject_buckets(
    subject_keys: tuple[str, ...], *, maximum_subjects_per_bucket: int
) -> dict[str, int]:
    if not subject_keys or len(set(subject_keys)) != len(subject_keys):
        raise ValueError("subject bucket assignment requires unique subjects")
    if tuple(sorted(subject_keys)) != subject_keys:
        raise ValueError("subject bucket assignment requires sorted subjects")
    if maximum_subjects_per_bucket < 1:
        raise ValueError("maximum subjects per bucket must be positive")
    bucket_count = max(1, math.ceil(len(subject_keys) / maximum_subjects_per_bucket))
    while True:
        assignments = {
            subject_key: int(
                hashlib.sha256(subject_key.encode("utf-8")).hexdigest(),
                16,
            )
            % bucket_count
            for subject_key in subject_keys
        }
        counts: dict[int, int] = {}
        for bucket in assignments.values():
            counts[bucket] = counts.get(bucket, 0) + 1
        if max(counts.values()) <= maximum_subjects_per_bucket:
            return assignments
        bucket_count += 1


def publish_dataset_revision(
    *,
    object_root: Path,
    manifest_root: Path,
    dataset_key: str,
    domain: RevisionDomain,
    subject_identity: SubjectIdentity,
    time_axis: TimeAxis,
    availability_axis: AvailabilityAxis = None,
    frame: pd.DataFrame,
    generation_fingerprint: str,
    schema_fingerprint: str,
    cleaning_version_fingerprint: str,
    source_identity_by_subject: dict[str, tuple[str, ...]],
    maximum_subjects_per_bucket: int = 32,
    parent: DatasetRevisionManifest | None = None,
) -> DatasetRevisionManifest:
    _validate_domain_axes(
        domain=domain,
        subject_identity=subject_identity,
        time_axis=time_axis,
        availability_axis=availability_axis,
    )
    panel = _validated_panel(
        frame,
        domain=domain,
        subject_identity=subject_identity,
        time_axis=time_axis,
        availability_axis=availability_axis,
    )
    subject_keys = tuple(
        sorted(str(value) for value in panel.index.get_level_values(subject_identity).unique())
    )
    source_identities = _validated_source_identities(
        source_identity_by_subject,
        expected_subject_keys=subject_keys,
        subject_identity=subject_identity,
    )
    if parent is not None:
        _validate_parent(
            parent,
            dataset_key=dataset_key,
            domain=domain,
            subject_identity=subject_identity,
            time_axis=time_axis,
            availability_axis=availability_axis,
        )
    buckets = stable_subject_buckets(
        subject_keys,
        maximum_subjects_per_bucket=maximum_subjects_per_bucket,
    )
    partitions: list[DatasetRevisionPartition] = []
    time_values = pd.DatetimeIndex(panel.index.get_level_values(time_axis))
    years = time_values.year
    subject_values = panel.index.get_level_values(subject_identity).astype(str)
    for year in sorted(set(int(value) for value in years)):
        for bucket in sorted(set(buckets.values())):
            members = tuple(
                subject_key for subject_key in subject_keys if buckets[subject_key] == bucket
            )
            selector = (years == year) & subject_values.isin(members)
            payload = panel.loc[selector].reset_index()
            if payload.empty:
                continue
            payload = payload.sort_values([subject_identity, time_axis], kind="mergesort")
            payload_subjects = tuple(sorted(set(payload[subject_identity].astype(str))))
            temporary = _temporary_parquet(payload, object_root)
            payload_hash = _file_sha256(temporary)
            object_path = object_root / payload_hash[:2] / f"{payload_hash}.parquet"
            object_path.parent.mkdir(parents=True, exist_ok=True)
            if object_path.exists():
                if _file_sha256(object_path) != payload_hash:
                    raise ValueError("content-addressed revision object is corrupt")
                temporary.unlink()
            else:
                os.replace(temporary, object_path)
            dates = pd.DatetimeIndex(payload[time_axis])
            key = f"domain={domain}/year={year}/subject_bucket={bucket:04d}"
            partitions.append(
                DatasetRevisionPartition(
                    partition_key=key,
                    domain=domain,
                    subject_identity=subject_identity,
                    time_axis=time_axis,
                    availability_axis=availability_axis,
                    year=year,
                    subject_bucket=bucket,
                    subject_keys=payload_subjects,
                    payload_hash=payload_hash,
                    relative_object_path=object_path.relative_to(object_root).as_posix(),
                    row_count=len(payload),
                    byte_count=object_path.stat().st_size,
                    coverage_start=dates.min().date(),
                    coverage_end=dates.max().date(),
                    source_fingerprints_by_subject={
                        subject_key: source_identities[subject_key]
                        for subject_key in payload_subjects
                    },
                )
            )
    manifest = DatasetRevisionManifest(
        dataset_key=dataset_key,
        domain=domain,
        subject_identity=subject_identity,
        time_axis=time_axis,
        availability_axis=availability_axis,
        generation_fingerprint=generation_fingerprint,
        parent_revision_fingerprint=(parent.revision_fingerprint if parent else None),
        schema_fingerprint=schema_fingerprint,
        cleaning_version_fingerprint=cleaning_version_fingerprint,
        coverage_start=time_values.min().date(),
        coverage_end=time_values.max().date(),
        row_count=len(panel),
        partitions=tuple(sorted(partitions, key=lambda item: item.partition_key)),
    )
    manifest_root.mkdir(parents=True, exist_ok=True)
    path = manifest_root / f"{manifest.revision_fingerprint}.json"
    document = manifest.model_dump_json(indent=2)
    if path.exists() and path.read_text(encoding="utf-8") != document:
        raise ValueError("dataset revision manifest identity collision")
    path.write_text(document, encoding="utf-8")
    return manifest


def publish_market_daily_revision(
    *,
    object_root: Path,
    manifest_root: Path,
    dataset_key: str,
    frame: pd.DataFrame,
    generation_fingerprint: str,
    schema_fingerprint: str,
    cleaning_version_fingerprint: str,
    source_identity_by_subject: dict[str, tuple[str, ...]],
    maximum_subjects_per_bucket: int = 32,
    parent: DatasetRevisionManifest | None = None,
) -> DatasetRevisionManifest:
    """Publish the canonical market domain through the one generic revision envelope."""

    return publish_dataset_revision(
        object_root=object_root,
        manifest_root=manifest_root,
        dataset_key=dataset_key,
        domain="market_daily_bar",
        subject_identity="listing_sid",
        time_axis="session_date",
        availability_axis=None,
        frame=frame,
        generation_fingerprint=generation_fingerprint,
        schema_fingerprint=schema_fingerprint,
        cleaning_version_fingerprint=cleaning_version_fingerprint,
        source_identity_by_subject=source_identity_by_subject,
        maximum_subjects_per_bucket=maximum_subjects_per_bucket,
        parent=parent,
    )


def resolve_dataset_revision(
    *,
    object_root: Path,
    manifest: DatasetRevisionManifest,
    as_of: date | None = None,
) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for partition in manifest.partitions:
        path = object_root / partition.relative_object_path
        if (
            not path.is_file()
            or path.stat().st_size != partition.byte_count
            or _file_sha256(path) != partition.payload_hash
        ):
            raise ValueError(
                f"dataset revision partition failed verification: {partition.partition_key}"
            )
        payload = pd.read_parquet(path)
        if len(payload) != partition.row_count:
            raise ValueError("dataset revision partition row count failed verification")
        required = {manifest.subject_identity, manifest.time_axis}
        if not required.issubset(payload.columns):
            raise ValueError("dataset revision partition is missing its declared axes")
        payload_subjects = tuple(sorted(set(payload[manifest.subject_identity].astype(str))))
        if payload_subjects != partition.subject_keys:
            raise ValueError("dataset revision partition subject scope failed verification")
        payload_times = _normalized_date_axis(payload[manifest.time_axis], label=manifest.time_axis)
        if set(payload_times.year) != {partition.year}:
            raise ValueError("dataset revision partition year scope failed verification")
        frames.append(payload)
    if not frames:
        raise ValueError("dataset revision has no partitions")
    frame = _validated_panel(
        pd.concat(frames, ignore_index=True).set_index(
            [manifest.subject_identity, manifest.time_axis]
        ),
        domain=manifest.domain,
        subject_identity=manifest.subject_identity,
        time_axis=manifest.time_axis,
        availability_axis=manifest.availability_axis,
    ).reset_index()
    frame[manifest.time_axis] = _normalized_date_axis(
        frame[manifest.time_axis], label=manifest.time_axis
    )
    if manifest.availability_axis is not None:
        if manifest.availability_axis not in frame.columns:
            raise ValueError("resolved revision is missing its availability axis")
        frame[manifest.availability_axis] = _normalized_date_axis(
            frame[manifest.availability_axis],
            label=manifest.availability_axis,
        )
    if as_of is not None:
        cutoff_axis = manifest.availability_axis or manifest.time_axis
        frame = frame.loc[frame[cutoff_axis] <= pd.Timestamp(as_of)]
    if frame.duplicated([manifest.subject_identity, manifest.time_axis]).any():
        raise ValueError("resolved dataset revision contains duplicate rows")
    return frame.sort_values(
        [manifest.subject_identity, manifest.time_axis],
        kind="mergesort",
    ).reset_index(drop=True)


def revision_diff(
    parent: DatasetRevisionManifest,
    child: DatasetRevisionManifest,
) -> dict[str, tuple[str, ...]]:
    _validate_parent(
        parent,
        dataset_key=child.dataset_key,
        domain=child.domain,
        subject_identity=child.subject_identity,
        time_axis=child.time_axis,
        availability_axis=child.availability_axis,
    )
    left = {item.partition_key: item.payload_hash for item in parent.partitions}
    right = {item.partition_key: item.payload_hash for item in child.partitions}
    return {
        "added": tuple(sorted(set(right) - set(left))),
        "removed": tuple(sorted(set(left) - set(right))),
        "changed": tuple(
            sorted(key for key in set(left).intersection(right) if left[key] != right[key])
        ),
        "reused": tuple(
            sorted(key for key in set(left).intersection(right) if left[key] == right[key])
        ),
    }


def load_dataset_revision_manifest(path: Path) -> DatasetRevisionManifest:
    return DatasetRevisionManifest.model_validate_json(path.read_text(encoding="utf-8"))


def _validated_panel(
    frame: pd.DataFrame,
    *,
    domain: RevisionDomain,
    subject_identity: SubjectIdentity,
    time_axis: TimeAxis,
    availability_axis: AvailabilityAxis,
) -> pd.DataFrame:
    if not isinstance(frame.index, pd.MultiIndex) or tuple(frame.index.names) != (
        subject_identity,
        time_axis,
    ):
        raise ValueError(
            f"revision frame must use {subject_identity}/{time_axis} index for {domain}"
        )
    if frame.index.has_duplicates or frame.empty:
        raise ValueError("revision frame must be nonempty and unique")
    result = frame.copy()
    subjects = tuple(
        _canonical_subject_key(value, subject_identity=subject_identity)
        for value in result.index.get_level_values(subject_identity)
    )
    times = _normalized_date_axis(result.index.get_level_values(time_axis), label=time_axis)
    result.index = pd.MultiIndex.from_arrays(
        [subjects, times],
        names=[subject_identity, time_axis],
    )
    if result.index.has_duplicates:
        raise ValueError("revision frame identities collide after canonicalization")
    if availability_axis is not None:
        if availability_axis not in result.columns:
            raise ValueError(f"{domain} requires {availability_axis}")
        available = _normalized_date_axis(result[availability_axis], label=availability_axis)
        if (available < times).any():
            raise ValueError("available_date cannot precede the observation_date")
        result[availability_axis] = available
    elif "available_date" in result.columns:
        raise ValueError(f"{domain} must not carry an undeclared availability axis")
    if domain == "market_daily_bar":
        result = _validated_market_identity(result)
    return result.sort_index()


def _validated_market_identity(frame: pd.DataFrame) -> pd.DataFrame:
    if "security_sid" not in frame.columns:
        raise ValueError("market daily revision must carry security_sid research mapping")
    if "asset_id" in frame.columns:
        raise ValueError("market daily revision must not carry ambiguous asset_id")
    result = frame.copy()
    result["security_sid"] = tuple(
        _canonical_sid(value, label="Security SID") for value in result["security_sid"]
    )
    identity_pairs = result.reset_index()[["listing_sid", "security_sid"]].drop_duplicates()
    if identity_pairs.duplicated("listing_sid").any():
        raise ValueError("one Listing SID cannot map to multiple Security SIDs")
    return result


def _validate_domain_axes(
    *,
    domain: RevisionDomain,
    subject_identity: SubjectIdentity,
    time_axis: TimeAxis,
    availability_axis: AvailabilityAxis,
) -> None:
    try:
        expected = _DOMAIN_AXES[domain]
    except KeyError as error:
        raise ValueError(f"unsupported revision domain: {domain}") from error
    if (subject_identity, time_axis, availability_axis) != expected:
        raise ValueError(
            f"{domain} requires subject/time/availability axes {expected}, got "
            f"{(subject_identity, time_axis, availability_axis)}"
        )


def _canonical_subject_key(value: object, *, subject_identity: SubjectIdentity) -> str:
    if subject_identity == "listing_sid":
        return _canonical_sid(value, label="Listing SID")
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{subject_identity} must be a nonempty canonical string")
    return value


def _canonical_sid(value: object, *, label: str) -> str:
    try:
        sid = uuid.UUID(str(value))
    except (TypeError, ValueError, AttributeError) as error:
        raise ValueError(f"{label} must be a UUID") from error
    return str(sid)


def _validated_source_identities(
    values: dict[str, tuple[str, ...]],
    *,
    expected_subject_keys: tuple[str, ...],
    subject_identity: SubjectIdentity,
) -> dict[str, tuple[str, ...]]:
    normalized: dict[str, tuple[str, ...]] = {}
    for raw_subject_key, fingerprints in values.items():
        subject_key = _canonical_subject_key(
            raw_subject_key,
            subject_identity=subject_identity,
        )
        if subject_key in normalized:
            raise ValueError("source identity contains duplicate canonical subjects")
        if not fingerprints or len(set(fingerprints)) != len(fingerprints):
            raise ValueError("source identity requires unique nonempty fingerprints")
        if any(
            len(fingerprint) != 64
            or any(character not in "0123456789abcdef" for character in fingerprint)
            for fingerprint in fingerprints
        ):
            raise ValueError("source identity fingerprints must be lowercase SHA-256 values")
        normalized[subject_key] = tuple(sorted(fingerprints))
    expected = set(expected_subject_keys)
    observed = set(normalized)
    if observed != expected:
        raise ValueError(
            "source identity subject scope does not match the revision panel: "
            f"missing={tuple(sorted(expected - observed))}, "
            f"unexpected={tuple(sorted(observed - expected))}"
        )
    return {key: normalized[key] for key in sorted(normalized)}


def _validate_parent(
    parent: DatasetRevisionManifest,
    *,
    dataset_key: str,
    domain: RevisionDomain,
    subject_identity: SubjectIdentity,
    time_axis: TimeAxis,
    availability_axis: AvailabilityAxis,
) -> None:
    if (
        parent.dataset_key,
        parent.domain,
        parent.subject_identity,
        parent.time_axis,
        parent.availability_axis,
    ) != (
        dataset_key,
        domain,
        subject_identity,
        time_axis,
        availability_axis,
    ):
        raise ValueError("parent revision identity or axes do not match the child")


def _normalized_date_axis(values: object, *, label: str) -> pd.DatetimeIndex:
    try:
        result = pd.DatetimeIndex(pd.to_datetime(values, errors="raise"))
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label} must contain valid dates") from error
    if result.hasnans:
        raise ValueError(f"{label} must not contain null dates")
    if result.tz is not None:
        raise ValueError(f"{label} must contain timezone-naive dates")
    if not result.equals(result.normalize()):
        raise ValueError(f"{label} must contain dates, not intraday timestamps")
    return result


def _temporary_parquet(frame: pd.DataFrame, root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".revision-", suffix=".parquet", dir=root)
    os.close(descriptor)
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
