from __future__ import annotations

import hashlib
import math
import os
import tempfile
from datetime import date
from pathlib import Path
from typing import Literal, Self

import pandas as pd
from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import StrictModel


class DatasetRevisionPartition(StrictModel):
    partition_key: str
    asset_domain: str
    calendar_year: int = Field(ge=1900, le=2200)
    asset_bucket: int = Field(ge=0)
    asset_ids: tuple[str, ...]
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    relative_object_path: str
    row_count: int = Field(ge=0)
    byte_count: int = Field(ge=0)
    coverage_start: date
    coverage_end: date
    source_identity_fingerprints: tuple[str, ...]

    @model_validator(mode="after")
    def validate_partition(self) -> Self:
        if self.coverage_start > self.coverage_end:
            raise ValueError("revision partition coverage is reversed")
        if not self.asset_ids or len(set(self.asset_ids)) != len(self.asset_ids):
            raise ValueError("revision partition requires unique assets")
        return self


class DatasetRevisionManifest(StrictModel):
    schema_version: Literal["v0.23.dataset_revision_manifest.v1"] = (
        "v0.23.dataset_revision_manifest.v1"
    )
    dataset_key: str
    asset_domain: str
    generation_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    parent_revision_fingerprint: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$"
    )
    schema_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    cleaning_version_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    coverage_start: date
    coverage_end: date
    row_count: int = Field(ge=0)
    partitions: tuple[DatasetRevisionPartition, ...]

    @model_validator(mode="after")
    def validate_manifest(self) -> Self:
        if self.coverage_start > self.coverage_end:
            raise ValueError("dataset revision coverage is reversed")
        keys = [item.partition_key for item in self.partitions]
        if len(set(keys)) != len(keys):
            raise ValueError("dataset revision partition keys must be unique")
        if self.row_count != sum(item.row_count for item in self.partitions):
            raise ValueError("dataset revision row count does not match partitions")
        if self.partitions:
            if self.coverage_start != min(item.coverage_start for item in self.partitions):
                raise ValueError("dataset revision coverage start does not match partitions")
            if self.coverage_end != max(item.coverage_end for item in self.partitions):
                raise ValueError("dataset revision coverage end does not match partitions")
        return self

    @property
    def revision_fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


def stable_asset_buckets(
    asset_ids: tuple[str, ...], *, maximum_assets_per_bucket: int
) -> dict[str, int]:
    if not asset_ids or len(set(asset_ids)) != len(asset_ids):
        raise ValueError("asset bucket assignment requires unique assets")
    if maximum_assets_per_bucket < 1:
        raise ValueError("maximum assets per bucket must be positive")
    bucket_count = max(1, math.ceil(len(asset_ids) / maximum_assets_per_bucket))
    while True:
        assignments = {
            asset_id: int(hashlib.sha256(asset_id.encode("utf-8")).hexdigest()[:16], 16)
            % bucket_count
            for asset_id in asset_ids
        }
        counts: dict[int, int] = {}
        for bucket in assignments.values():
            counts[bucket] = counts.get(bucket, 0) + 1
        if max(counts.values()) <= maximum_assets_per_bucket:
            return assignments
        bucket_count += 1


def publish_dataset_revision(
    *,
    object_root: Path,
    manifest_root: Path,
    dataset_key: str,
    asset_domain: str,
    frame: pd.DataFrame,
    generation_fingerprint: str,
    schema_fingerprint: str,
    cleaning_version_fingerprint: str,
    source_identity_by_asset: dict[str, tuple[str, ...]],
    maximum_assets_per_bucket: int = 32,
    parent: DatasetRevisionManifest | None = None,
) -> DatasetRevisionManifest:
    panel = _validated_panel(frame)
    asset_ids = tuple(
        sorted(str(value) for value in panel.index.get_level_values("asset_id").unique())
    )
    buckets = stable_asset_buckets(
        asset_ids, maximum_assets_per_bucket=maximum_assets_per_bucket
    )
    partitions: list[DatasetRevisionPartition] = []
    years = panel.index.get_level_values("session_date").year
    asset_axis = panel.index.get_level_values("asset_id").astype(str)
    for year in sorted(set(int(value) for value in years)):
        for bucket in sorted(set(buckets.values())):
            members = tuple(asset for asset in asset_ids if buckets[asset] == bucket)
            selector = (years == year) & asset_axis.isin(members)
            payload = panel.loc[selector].reset_index()
            if payload.empty:
                continue
            payload = payload.sort_values(["asset_id", "session_date"], kind="mergesort")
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
            dates = pd.to_datetime(payload["session_date"])
            key = f"domain={asset_domain}/year={year}/bucket={bucket:04d}"
            partitions.append(
                DatasetRevisionPartition(
                    partition_key=key,
                    asset_domain=asset_domain,
                    calendar_year=year,
                    asset_bucket=bucket,
                    asset_ids=members,
                    payload_hash=payload_hash,
                    relative_object_path=object_path.relative_to(object_root).as_posix(),
                    row_count=len(payload),
                    byte_count=object_path.stat().st_size,
                    coverage_start=dates.min().date(),
                    coverage_end=dates.max().date(),
                    source_identity_fingerprints=tuple(
                        sorted(
                            fingerprint
                            for asset in members
                            for fingerprint in source_identity_by_asset.get(asset, ())
                        )
                    ),
                )
            )
    manifest = DatasetRevisionManifest(
        dataset_key=dataset_key,
        asset_domain=asset_domain,
        generation_fingerprint=generation_fingerprint,
        parent_revision_fingerprint=(parent.revision_fingerprint if parent else None),
        schema_fingerprint=schema_fingerprint,
        cleaning_version_fingerprint=cleaning_version_fingerprint,
        coverage_start=pd.Timestamp(panel.index.get_level_values("session_date").min()).date(),
        coverage_end=pd.Timestamp(panel.index.get_level_values("session_date").max()).date(),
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


def resolve_dataset_revision(
    *, object_root: Path, manifest: DatasetRevisionManifest, as_of: date | None = None
) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for partition in manifest.partitions:
        path = object_root / partition.relative_object_path
        if not path.is_file() or _file_sha256(path) != partition.payload_hash:
            raise ValueError(
                "dataset revision partition failed verification: "
                f"{partition.partition_key}"
            )
        frames.append(pd.read_parquet(path))
    if not frames:
        raise ValueError("dataset revision has no partitions")
    frame = pd.concat(frames, ignore_index=True)
    frame["session_date"] = pd.to_datetime(frame["session_date"])
    if as_of is not None:
        frame = frame.loc[frame["session_date"] <= pd.Timestamp(as_of)]
    if frame.duplicated(["asset_id", "session_date"]).any():
        raise ValueError("resolved dataset revision contains duplicate rows")
    return frame.sort_values(["asset_id", "session_date"], kind="mergesort").reset_index(drop=True)


def revision_diff(
    parent: DatasetRevisionManifest, child: DatasetRevisionManifest
) -> dict[str, tuple[str, ...]]:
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


def _validated_panel(frame: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(frame.index, pd.MultiIndex) or tuple(frame.index.names) != (
        "asset_id",
        "session_date",
    ):
        raise ValueError("canonical revision frame must use asset_id/session_date index")
    if frame.index.has_duplicates or frame.empty:
        raise ValueError("canonical revision frame must be nonempty and unique")
    result = frame.copy().sort_index()
    sessions = pd.to_datetime(result.index.get_level_values("session_date"))
    result.index = pd.MultiIndex.from_arrays(
        [result.index.get_level_values("asset_id").astype(str), sessions],
        names=["asset_id", "session_date"],
    )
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
