"""Trace conflicting member identities to immutable import evidence and source code."""

import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
from curl_cffi import requests
from sqlalchemy import create_engine

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.providers import capture_http
from style_rotation.data.ingestion.repository import IngestionRepository


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_required")
    legacy = Path(os.environ["LOCALAPPDATA"]) / "MigratoryBird/archive/v024-data/qualified-history"
    manifest = (
        legacy
        / "manifests/bb/bba93c4f4b30f1dae1f66c89f06c382cc398ed097f26026a558d67b6760859d9.json"
    )
    document = json.loads(manifest.read_bytes())
    obj = next(x for x in document["objects"] if x["role"] == "membership_event_evidence")
    evidence = legacy / obj["object_uri"]
    if hashlib.sha256(evidence.read_bytes()).hexdigest() != obj["content_hash"]:
        raise ValueError("legacy_membership_evidence_hash_mismatch")
    frame = pd.read_parquet(evidence)
    target_hash = "6b65c871548de37b6bf142b7b9f935c45f62dea0a10306e6e6195c431bb5f213"
    suspect = frame.loc[frame.source_row_sha256.eq(target_hash)]
    if set(suspect.source_symbol) != {"amcr", "cci", "chd", "cnc", "fisv", "hubb", "pfg"}:
        raise ValueError("suspect_snapshot_scope_changed")
    source = subprocess.run(
        ["git", "show", "011fb78:src/style_rotation/data/refresh/stock_current.py"],
        cwd=root,
        check=True,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    ).stdout
    repo = IngestionRepository(engine, DockerVolumeBlobStore())
    url = "https://investors.vivmarkresidential.com/news-events/press-releases/detail/113/vivmark-residential-launches-as-one-of-the-countrys-leading-real-estate-companies"
    with requests.Session(impersonate="chrome") as client:
        snapshot, raw, status = capture_http(
            repo,
            client=client,
            url=url,
            series_key="issuer_identity_review_v1",
            subject_key="EQR-AVB-VMRK",
        )
    if status != 200 or b"2.793" not in raw.payload or b"August 18, 2026" not in raw.payload:
        raise ValueError("issuer_merger_evidence_unavailable_or_changed")
    report = dict(
        checked_at=datetime.now(UTC).isoformat(),
        legacy_import_manifest_hash=hashlib.sha256(manifest.read_bytes()).hexdigest(),
        membership_event_object_hash=obj["content_hash"],
        suspect_events=json.loads(suspect.to_json(orient="records", date_format="iso")),
        legacy_code=dict(
            commit="011fb78",
            path="src/style_rotation/data/refresh/stock_current.py",
            sha256=hashlib.sha256(source).hexdigest(),
            member_selection=(
                "latest member snapshot INNER JOIN latest security_profile, "
                "non-null asset id and symbol"
            ),
            publication="filtered acquisition members are written back as a membership snapshot",
            evidence_promotion="previous generated estimated snapshots are replayed as confirmed",
        ),
        findings=[
            "The seven removals share one derived snapshot, "
            "not seven index deletion announcements.",
            "Legacy refresh mixes acquisition eligibility with index membership.",
            "Replaying the derived snapshot upgrades estimated knowledge "
            "to confirmed without new evidence.",
            "Per-security registry exclusion reasons at the original refresh "
            "still require recovery; do not infer delisting.",
            "EQR/VMRK mismatch requires effective-dated security continuity; "
            "AVB conversion is a separate corporate action.",
        ],
        issuer_evidence=dict(
            url=url,
            snapshot_id=str(snapshot),
            content_hash=hashlib.sha256(raw.payload).hexdigest(),
            observed_at=raw.fetched_at.isoformat(),
            effective_trading_date="2026-08-18",
            avb_exchange_ratio="2.793",
        ),
        data_correction_activated=False,
        full_history_certified=False,
    )
    out = root / "reports/v0.30/p1/membership-root-cause-20260930.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            dict(suspect_events=len(suspect), issuer_snapshot=str(snapshot), report=str(out))
        )
    )
    engine.dispose()


if __name__ == "__main__":
    main()
