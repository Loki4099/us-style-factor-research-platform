from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pandas as pd
from pydantic import Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import StrictModel
from style_rotation.v023.processing_diagnostic_contracts import BundlePolicy


class ProcessingNodeBundleRequest(StrictModel):
    schema_version: str = "v0.23.processing_node_bundle_request.v1"
    construction_snapshot_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    base_factor_materialization_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_publication_id: UUID
    asset_set_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    calculation_context_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    evaluation_start: date
    evaluation_end: date
    node_fingerprints: tuple[str, ...]
    terminal_node_fingerprints: tuple[str, ...] = ()

    @model_validator(mode="after")
    def validate_request(self) -> ProcessingNodeBundleRequest:
        if self.evaluation_start > self.evaluation_end:
            raise ValueError("bundle evaluation interval is reversed")
        if not self.node_fingerprints:
            raise ValueError("bundle requires at least one intermediate node")
        if len(set(self.node_fingerprints)) != len(self.node_fingerprints):
            raise ValueError("bundle node fingerprints must be unique")
        copied_terminals = set(self.node_fingerprints).intersection(
            self.terminal_node_fingerprints
        )
        if copied_terminals:
            raise ValueError("bundle must not copy terminal node values")
        for fingerprint in (*self.node_fingerprints, *self.terminal_node_fingerprints):
            invalid_fingerprint = len(fingerprint) != 64 or any(
                char not in "0123456789abcdef" for char in fingerprint
            )
            if invalid_fingerprint:
                raise ValueError("bundle node fingerprint must be SHA-256")
        return self

    @property
    def context_fingerprint(self) -> str:
        document = self.model_dump(mode="json", exclude={"node_fingerprints"})
        return sha256_hexdigest(document)

    @property
    def bundle_fingerprint(self) -> str:
        return sha256_hexdigest(
            {
                "contract": "v0.23.processing_node_bundle.v1",
                "context_fingerprint": self.context_fingerprint,
                "node_fingerprints": tuple(sorted(self.node_fingerprints)),
            }
        )


@dataclass(frozen=True, slots=True)
class ProcessingNodeBundleResult:
    bundle_fingerprint: str
    context_fingerprint: str
    directory: Path
    manifest_path: Path
    node_fingerprints: tuple[str, ...]
    row_count: int
    partition_count: int
    reused: bool


def write_processing_node_bundle(
    *,
    root: Path,
    request: ProcessingNodeBundleRequest,
    outputs: dict[str, pd.Series],
    policy: BundlePolicy,
) -> ProcessingNodeBundleResult:
    if set(outputs) != set(request.node_fingerprints):
        raise ValueError("bundle outputs do not exactly match requested nodes")
    frame = _validated_frame(outputs)
    session_dates = frame.index.get_level_values("session_date")
    frame = frame.loc[
        (session_dates >= pd.Timestamp(request.evaluation_start))
        & (session_dates <= pd.Timestamp(request.evaluation_end))
    ]
    if frame.empty:
        raise ValueError("bundle contains no rows in its evaluation interval")
    target = root / request.bundle_fingerprint[:2] / request.bundle_fingerprint
    cached = _read_verified_manifest(target, request.bundle_fingerprint)
    if cached is not None:
        return _result(target, cached, reused=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{request.bundle_fingerprint}.", dir=target.parent))
    try:
        partitions: list[dict[str, object]] = []
        ordered_nodes = tuple(sorted(outputs))
        chunks = tuple(
            ordered_nodes[offset : offset + policy.maximum_node_columns_per_chunk]
            for offset in range(0, len(ordered_nodes), policy.maximum_node_columns_per_chunk)
        )
        years = frame.index.get_level_values("session_date").year
        for year in sorted(set(int(value) for value in years)):
            year_frame = frame.loc[years == year]
            for chunk_ordinal, columns in enumerate(chunks):
                payload = year_frame.loc[:, list(columns)].reset_index()
                path = temporary / f"year={year}" / f"nodes-{chunk_ordinal:04d}.parquet"
                path.parent.mkdir(parents=True, exist_ok=True)
                payload.to_parquet(path, index=False, compression="zstd")
                partitions.append(
                    {
                        "year": year,
                        "chunk_ordinal": chunk_ordinal,
                        "columns": columns,
                        "relative_path": path.relative_to(temporary).as_posix(),
                        "row_count": len(payload),
                        "byte_count": path.stat().st_size,
                        "sha256": _file_sha256(path),
                    }
                )
        manifest: dict[str, Any] = {
            "schema_version": "v0.23.processing_node_bundle.v1",
            "bundle_fingerprint": request.bundle_fingerprint,
            "context_fingerprint": request.context_fingerprint,
            "request": request.model_dump(mode="json"),
            "payload_format": policy.payload_format,
            "node_fingerprints": ordered_nodes,
            "row_count": len(frame),
            "partitions": partitions,
        }
        (temporary / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            + "\n",
            encoding="utf-8",
        )
        if target.exists():
            cached = _read_verified_manifest(target, request.bundle_fingerprint)
            if cached is not None:
                shutil.rmtree(temporary)
                return _result(target, cached, reused=True)
            raise ValueError("existing processing node bundle failed checksum validation")
        os.replace(temporary, target)
    except BaseException:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise
    return _result(target, manifest, reused=False)


def bundle_coverage(
    *, root: Path, context_fingerprint: str
) -> dict[str, tuple[Path, ...]]:
    coverage: dict[str, list[Path]] = {}
    if not root.exists():
        return {}
    for manifest_path in root.glob("*/*/manifest.json"):
        try:
            document = json.loads(manifest_path.read_text(encoding="utf-8"))
            fingerprint = str(document["bundle_fingerprint"])
            if document.get("context_fingerprint") != context_fingerprint:
                continue
            if _read_verified_manifest(manifest_path.parent, fingerprint) is None:
                continue
            for node in document["node_fingerprints"]:
                coverage.setdefault(str(node), []).append(manifest_path)
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            continue
    return {key: tuple(sorted(paths)) for key, paths in coverage.items()}


def missing_bundle_nodes(
    *, root: Path, context_fingerprint: str, requested_nodes: tuple[str, ...]
) -> tuple[str, ...]:
    covered = bundle_coverage(root=root, context_fingerprint=context_fingerprint)
    return tuple(node for node in dict.fromkeys(requested_nodes) if node not in covered)


def load_processing_node_bundle(manifest_path: Path) -> ProcessingNodeBundleResult:
    if manifest_path.name != "manifest.json":
        raise ValueError("processing node bundle path must reference manifest.json")
    try:
        document = json.loads(manifest_path.read_text(encoding="utf-8"))
        fingerprint = str(document["bundle_fingerprint"])
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("processing node bundle manifest is invalid") from error
    verified = _read_verified_manifest(manifest_path.parent, fingerprint)
    if verified is None:
        raise ValueError("processing node bundle failed checksum verification")
    return _result(manifest_path.parent, verified, reused=True)


def load_processing_node_values(
    result: ProcessingNodeBundleResult,
    *,
    node_fingerprints: tuple[str, ...] | None = None,
) -> dict[str, pd.Series]:
    """Read selected semantic-node columns after verifying the complete bundle."""

    document = _read_verified_manifest(result.directory, result.bundle_fingerprint)
    if document is None:
        raise ValueError("processing node bundle failed checksum verification")
    selected = node_fingerprints or result.node_fingerprints
    if not selected or not set(selected).issubset(result.node_fingerprints):
        raise ValueError("processing node bundle column request is invalid")
    pieces: dict[str, list[pd.DataFrame]] = {key: [] for key in selected}
    for partition in document["partitions"]:
        available = tuple(key for key in selected if key in partition["columns"])
        if not available:
            continue
        path = result.directory / partition["relative_path"]
        frame = pd.read_parquet(
            path,
            columns=["asset_id", "session_date", *available],
        )
        for key in available:
            pieces[key].append(frame[["asset_id", "session_date", key]])
    values: dict[str, pd.Series] = {}
    for key, frames in pieces.items():
        if not frames:
            raise ValueError(f"processing node bundle column is absent: {key}")
        combined = pd.concat(frames, ignore_index=True)
        combined["asset_id"] = combined["asset_id"].astype(str)
        combined["session_date"] = pd.to_datetime(combined["session_date"])
        values[key] = pd.to_numeric(
            combined.set_index(["asset_id", "session_date"])[key],
            errors="coerce",
        ).astype("float64").sort_index()
    return values


def _validated_frame(outputs: dict[str, pd.Series]) -> pd.DataFrame:
    indexes = []
    normalized: dict[str, pd.Series] = {}
    for fingerprint, values in outputs.items():
        if not isinstance(values.index, pd.MultiIndex) or tuple(values.index.names) != (
            "asset_id",
            "session_date",
        ):
            raise ValueError(f"bundle node {fingerprint} must use asset_id/session_date index")
        if values.index.has_duplicates:
            raise ValueError(f"bundle node {fingerprint} contains duplicate rows")
        normalized[fingerprint] = pd.to_numeric(values, errors="coerce").astype("float64")
        indexes.append(values.index)
    if any(not indexes[0].equals(index) for index in indexes[1:]):
        raise ValueError("bundle node indexes must be identical")
    return pd.DataFrame(normalized).sort_index()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_verified_manifest(target: Path, fingerprint: str) -> dict[str, Any] | None:
    path = target / "manifest.json"
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if document.get("bundle_fingerprint") != fingerprint:
            return None
        for partition in document["partitions"]:
            payload = target / partition["relative_path"]
            if not payload.is_file() or _file_sha256(payload) != partition["sha256"]:
                return None
        return cast(dict[str, Any], document)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _result(
    target: Path, manifest: dict[str, Any], *, reused: bool
) -> ProcessingNodeBundleResult:
    return ProcessingNodeBundleResult(
        bundle_fingerprint=str(manifest["bundle_fingerprint"]),
        context_fingerprint=str(manifest["context_fingerprint"]),
        directory=target,
        manifest_path=target / "manifest.json",
        node_fingerprints=tuple(manifest["node_fingerprints"]),
        row_count=int(manifest["row_count"]),
        partition_count=len(manifest["partitions"]),
        reused=reused,
    )
