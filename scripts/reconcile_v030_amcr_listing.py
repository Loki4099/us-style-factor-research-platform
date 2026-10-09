"""Offline evidence-reviewed AMCR listing boundary correction and raw quarantine."""

import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path

from canonical_catalog_correction import correct_listing_start
from sqlalchemy import create_engine, text

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.repository import IngestionRepository
from style_rotation.data.providers.snapshots import RawFetch
from style_rotation.data.unified import UnifiedAssetData

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/v0.30/p1/unified-migration"


def main():
    cfg = json.loads((ROOT / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    lake = DockerVolumeBlobStore()
    repo = IngestionRepository(engine, lake)
    evidence = json.loads((OUT / "amcr-listing-evidence.json").read_bytes())
    body = lake.read(evidence["content_hash"]).decode("utf-8").lower()
    if "june 11, 2019" not in body or "began trading" not in body:
        raise ValueError("official_listing_evidence_not_verified")
    items = json.loads(
        (
            ROOT
            / "reports/v0.30/p1/unification-audit-20261006/organized"
            / "identity-migration-candidates.json"
        ).read_bytes()
    )
    item = next(i for i in items if i["security_key"] == "v024:amcr")
    assets = UnifiedAssetData(
        engine, Path(cfg["output_root"]) / "asset-data", historical_assembly=True
    )
    boundary = date(2019, 6, 11)
    receipt = dict(
        security_sid=item["security_sid"],
        boundary=str(boundary),
        evidence=evidence,
        corrections=[],
        exclusions=[],
        rationale=("NYSE listing began with Bemis merger, not a simple ticker rename; "
                   "unverified predecessor prices cannot be AMCR USD listing history"),
    )
    with engine.connect() as c:
        receipt["current_membership"] = [
            dict(r)
            for r in c.execute(
                text("""SELECT m.effective_from,m.effective_to,m.known_at
          FROM data.universe_membership_interval m JOIN data.universe_membership_head h
          USING(membership_revision_id) WHERE m.security_sid=:s"""),
                dict(s=item["security_sid"]),
            ).mappings()
        ]
    for sid in [item["old_listing"], *item["target_candidates"]]:
        ref = assets.reference(sid, "market_daily_bar")
        frame = assets.read(ref)
        removed = frame.loc[frame.session_date.dt.date < boundary]
        if not removed.empty:
            payload = json.dumps(
                dict(
                    schema="excluded_listing_history.v1",
                    listing_sid=sid,
                    revision_id=str(ref.dataset_revision_id),
                    official_source=evidence,
                    boundary=str(boundary),
                    rows=json.loads(removed.to_json(orient="records", date_format="iso")),
                ),
                sort_keys=True,
            ).encode()
            now = datetime.now(UTC)
            snapshot = repo.capture(
                RawFetch(
                    now,
                    now,
                    now,
                    "application/json",
                    dict(listing_sid=sid, purpose="quarantine_prelisting_history"),
                    dict(exclusion_reason="not_verified_for_us_listing"),
                    payload,
                ),
                series_key="canonical_listing_history_quarantine.v1",
                subject_key=sid,
            )
            digest = hashlib.sha256(payload).hexdigest()
            if lake.read(digest) != payload:
                raise ValueError("quarantine_readback_failed")
            receipt["exclusions"].append(
                dict(
                    listing_sid=sid,
                    rows=len(removed),
                    start=str(removed.session_date.min().date()),
                    end=str(removed.session_date.max().date()),
                    archive_snapshot=str(snapshot),
                    archive_hash=digest,
                )
            )
        with engine.connect() as c:
            start = c.scalar(
                text("SELECT valid_from FROM catalog.listing WHERE listing_sid=:id"), dict(id=sid)
            )
        if start == boundary:
            continue
        correction = correct_listing_start(
            engine,
            listing_sid=sid,
            expected_start=start,
            corrected_start=boundary,
            source_snapshot_id=evidence["snapshot_id"],
            reason=receipt["rationale"],
        )
        receipt["corrections"].append(correction)
    receipt["decision"] = "user_authorized_source_verified_boundary"
    receipt["heads_changed"] = False
    (OUT / "amcr-boundary-correction.json").write_text(
        json.dumps(receipt, default=str, indent=2), encoding="utf-8"
    )
    print(json.dumps(receipt, default=str))


if __name__ == "__main__":
    main()
