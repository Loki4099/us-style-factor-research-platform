"""Versioned rolling evidence. HTTP reads summaries; full reconstruction is explicit."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

from style_rotation.runtime.integrity import FILES, confined

SCHEMA = "rolling_result.v2"
SUMMARY_SCHEMA = "rolling_summary.v1"
MAX_SUMMARY = 2 * 1024**2


def write_json(root, document, *, kind, schema, manifest=False):
    root = Path(root).resolve()
    directory = root if manifest else root / "objects"
    directory.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="pending-", suffix=".tmp", dir=directory)
    digest = hashlib.sha256()
    try:
        payload = json.dumps(
            document,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
        digest.update(payload)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            del payload
            stream.flush()
            os.fsync(stream.fileno())
        sha = digest.hexdigest()
        path = directory / (sha + ".json")
        size = Path(temporary).stat().st_size
        if path.exists():
            FILES.verify(path, sha, size=size)
        else:
            os.replace(temporary, path)
        FILES.verify(path, sha, size=size)
        return dict(
            kind=kind, schema=schema, path=path.relative_to(root).as_posix(), sha256=sha, bytes=size
        )
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def object_json(root, ref, *, force=False):
    path = confined(root, ref["path"])
    FILES.verify(path, ref["sha256"], size=ref["bytes"], force=force)
    return json.loads(path.read_bytes())


def path_summary(evidence):
    rows = evidence["daily_path"]
    step = max(1, (len(rows) + 598) // 599)
    sample = rows[::step]
    if rows and sample[-1] != rows[-1]:
        sample.append(rows[-1])
    return dict(
        cost_profile=evidence.get("cost_profile", "unrecorded"),
        metrics=evidence["metrics"],
        series=sample,
        latest_valuation=rows[-1] if rows else None,
        latest_holdings=[
            h
            for h in evidence.get("holdings", ())
            if rows and h["session_date"] == rows[-1]["session_date"]
        ],
        recent_trades=evidence.get("trades", [])[-20:],
        unknown_status_sessions=sum(bool(r.get("unknown_status_held_sids")) for r in rows),
        unknown_status_subjects=sorted(
            {
                sid
                for r in rows
                for sid in (r.get("unknown_status_held_sids") or "").split("|")
                if sid
            }
        ),
    )


def bound_summary(document):
    # Preserve latest holdings/trades and endpoints; only chart density is reduced.
    while len(json.dumps(document, default=str, ensure_ascii=False).encode()) > MAX_SUMMARY:
        reduced = False
        for path in document["paths"]:
            rows = path["series"]
            if len(rows) > 2:
                sample = rows[::2]
                if sample[-1] != rows[-1]:
                    sample.append(rows[-1])
                path["series"] = sample
                reduced = True
        if not reduced:
            raise ValueError("rolling_summary_exceeds_budget")
    return document


def publish(root, metadata, paths, provenance):
    root = Path(root)
    common = write_json(
        root,
        dict(schema="rolling_common.v1", provenance=provenance),
        kind="common_evidence",
        schema="rolling_common.v1",
    )
    refs, summaries = [], []
    for evidence in paths:
        evidence = dict(evidence)
        embedded = evidence.pop("provenance", None)
        if embedded and embedded != provenance:
            raise ValueError("rolling_common_provenance_differs")
        evidence["provenance_ref"] = common
        evidence["schema"] = "rolling_cost.v1"
        ref = write_json(root, evidence, kind="cost_evidence", schema="rolling_cost.v1")
        refs.append(ref)
        summaries.append(path_summary(evidence))
    summary_doc = dict(schema=SUMMARY_SCHEMA, metadata=metadata, paths=summaries)
    bound_summary(summary_doc)
    summary = write_json(root, summary_doc, kind="summary", schema=SUMMARY_SCHEMA)
    manifest = dict(metadata, schema=SCHEMA, evidence=common, paths=refs, summary=summary)
    reference = write_json(root, manifest, kind="manifest", schema=SCHEMA, manifest=True)
    path = confined(root, reference["path"])
    read_manifest(path, reference["sha256"], force=True)
    return path, reference["sha256"]


def read_manifest(path, digest, *, force=False):
    path = Path(path)
    FILES.verify(path, digest, force=force)
    if path.stat().st_size > MAX_SUMMARY:
        raise ValueError("rolling_manifest_exceeds_budget")
    document = json.loads(path.read_bytes())
    if document.get("schema") != SCHEMA:
        raise ValueError("rolling_manifest_schema_invalid")
    for ref in [document["evidence"], document["summary"], *document["paths"]]:
        FILES.verify(
            confined(path.parent, ref["path"]), ref["sha256"], size=ref["bytes"], force=force
        )
    if (
        document["summary"]["schema"] != SUMMARY_SCHEMA
        or document["summary"]["bytes"] > MAX_SUMMARY
    ):
        raise ValueError("rolling_summary_schema_or_size_invalid")
    return document


def is_manifest(path):
    # New roots have small, explicit schemas. Never parse a giant legacy document here.
    return (
        Path(path).stat().st_size <= MAX_SUMMARY
        and json.loads(Path(path).read_bytes()).get("schema") == SCHEMA
    )


def read_summary(path, digest):
    path = Path(path)
    if is_manifest(path):
        manifest = read_manifest(path, digest)
        summary = object_json(path.parent, manifest["summary"])
        metadata = {
            k: v for k, v in manifest.items() if k not in {"schema", "evidence", "paths", "summary"}
        }
        if summary.get("schema") != SUMMARY_SCHEMA or summary["metadata"] != metadata:
            raise ValueError("rolling_summary_binding_differs")
        return summary
    # Explicit maintenance must first generate this receipt. Requests never adapt legacy JSON.
    receipt = path.parent / "legacy-summaries" / (digest + ".json")
    if not receipt.is_file():
        raise LookupError("rolling_legacy_summary_not_prepared")
    FILES.verify(path, digest)
    marker = json.loads(receipt.read_bytes())
    if marker.get("source_sha256") != digest:
        raise ValueError("rolling_legacy_source_differs")
    summary = object_json(path.parent, marker["summary"])
    if summary.get("schema") != SUMMARY_SCHEMA or summary.get("source_sha256") != digest:
        raise ValueError("rolling_legacy_summary_binding_differs")
    return summary


def adapt_legacy(path, digest):
    path = Path(path)
    if is_manifest(path):
        read_manifest(path, digest)
        return "native"
    receipt = path.parent / "legacy-summaries" / (digest + ".json")
    if receipt.exists():
        read_summary(path, digest)
        return "reused"
    FILES.verify(path, digest, force=True)
    document = json.loads(path.read_bytes())
    summary = dict(
        schema=SUMMARY_SCHEMA,
        source_sha256=digest,
        metadata={k: v for k, v in document.items() if k != "paths"},
        paths=[path_summary(p) for p in document["paths"]],
    )
    bound_summary(summary)
    ref = write_json(path.parent, summary, kind="summary", schema=SUMMARY_SCHEMA)
    # Atomic receipt, bound to the verified old bytes; old evidence is never overwritten.
    marker = dict(source_sha256=digest, summary=ref)
    receipt.parent.mkdir(exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="pending-", suffix=".tmp", dir=receipt.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(marker, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, receipt)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return "prepared"


def read_complete(path, digest):
    path = Path(path)
    if not is_manifest(path):
        FILES.verify(path, digest)
        return json.loads(path.read_bytes())
    manifest = read_manifest(path, digest)
    common = object_json(path.parent, manifest["evidence"])
    paths = []
    for ref in manifest["paths"]:
        cost = object_json(path.parent, ref)
        if cost.pop("provenance_ref") != manifest["evidence"]:
            raise ValueError("rolling_cost_binding_differs")
        cost.pop("schema")
        cost["provenance"] = common["provenance"]
        paths.append(cost)
    return {
        **{
            k: v for k, v in manifest.items() if k not in {"schema", "evidence", "paths", "summary"}
        },
        "paths": paths,
    }
