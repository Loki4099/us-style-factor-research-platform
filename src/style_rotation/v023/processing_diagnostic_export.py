from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
import zipfile
from pathlib import Path

from sqlalchemy import Engine, text


def build_processing_diagnostic_export(
    engine: Engine,
    *,
    diagnostic_set_id: uuid.UUID,
    payload_root: Path,
    export_root: Path,
) -> Path:
    """Build a verified deterministic ZIP for one immutable diagnostic set."""

    with engine.connect() as connection:
        diagnostic = connection.execute(
            text(
                "SELECT processing_diagnostic_set_id,result_artifact_id,definition_id,"
                "diagnostic_fingerprint,dataset_publication_id,"
                "calculation_context_fingerprint,evaluation_context_fingerprint,frequency,"
                "target_artifact_id,metric_engine_version,coverage_start,coverage_end,"
                "availability,periodic_payload_manifest FROM "
                "factor.v023_processing_diagnostic_set WHERE "
                "processing_diagnostic_set_id=:id"
            ),
            {"id": diagnostic_set_id},
        ).mappings().one_or_none()
        if diagnostic is None:
            raise LookupError(f"processing diagnostic set was not found: {diagnostic_set_id}")
        summaries = [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT semantic_node_fingerprint,metric_family,eligible,reason_code,"
                    "expected_count,observed_count,coverage_ratio,summary_document FROM "
                    "factor.v023_processing_node_diagnostic_summary WHERE "
                    "processing_diagnostic_set_id=:id ORDER BY semantic_node_fingerprint"
                ),
                {"id": diagnostic_set_id},
            ).mappings()
        ]
        edges = [
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT parent_fingerprint,child_fingerprint,ordinal,diagnostic_document "
                    "FROM factor.v023_processing_edge_diagnostic WHERE "
                    "processing_diagnostic_set_id=:id ORDER BY ordinal"
                ),
                {"id": diagnostic_set_id},
            ).mappings()
        ]
    periodic = dict(diagnostic["periodic_payload_manifest"])
    periodic_path = payload_root / str(periodic["relative_path"])
    expected_hash = str(periodic["payload_hash"])
    if not periodic_path.is_file() or _sha256(periodic_path) != expected_hash:
        raise ValueError("periodic diagnostic sidecar failed checksum verification")
    files = {
        "node_summaries.json": _json_bytes(summaries),
        "edge_diagnostics.json": _json_bytes(
            {
                "interpretation": "descriptive_change_not_causal_contribution",
                "edges": edges,
            }
        ),
        "periodic_metrics.parquet": periodic_path.read_bytes(),
    }
    manifest = {
        "schema_version": "v0.23.processing_diagnostic_export.v1",
        "diagnostic": {
            key: value
            for key, value in dict(diagnostic).items()
            if key != "periodic_payload_manifest"
        },
        "files": [
            {
                "path": name,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "bytes": len(payload),
            }
            for name, payload in sorted(files.items())
        ],
    }
    files["manifest.json"] = _json_bytes(manifest)
    export_root.mkdir(parents=True, exist_ok=True)
    target = export_root / f"{diagnostic['diagnostic_fingerprint']}.zip"
    if target.exists():
        _verify_zip(target, files)
        return target
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".processing-diagnostic-", suffix=".zip", dir=export_root
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, payload in sorted(files.items()):
                info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                archive.writestr(info, payload)
        _verify_zip(temporary, files)
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return target


def _json_bytes(value: object) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, default=str) + "\n"
    ).encode("utf-8")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_zip(path: Path, expected: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path) as archive:
        if set(archive.namelist()) != set(expected):
            raise ValueError("diagnostic export ZIP has an invalid file set")
        for name, payload in expected.items():
            if archive.read(name) != payload:
                raise ValueError(f"diagnostic export ZIP failed verification: {name}")
