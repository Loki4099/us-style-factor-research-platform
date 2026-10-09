"""Explicit evidence-bound identity repair; not an automatic reader fallback."""

import hashlib
import json
from datetime import date
from pathlib import Path

from bs4 import BeautifulSoup
from curl_cffi import requests
from sqlalchemy import create_engine, text

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.providers import capture_http
from style_rotation.data.ingestion.repository import IngestionRepository

OUT = Path("reports/v0.30/p1/four-boundary-repair-20261007")
URL = "https://www.miaxglobal.com/alert/2026/10/05/miax-exchange-group-options-markets-change-market-underlying-security-used-2"
SID = "eb2f1858-532c-5d8a-b47b-608b1b96dcd9"
OLD = "0ca43583-416d-5547-b1af-424c71f9aa1c"
NEW = "8699fd7b-4c5a-5685-8246-09ca4baea814"


def main():
    backup = json.loads((OUT / "backup.json").read_bytes())
    with Path(backup["database_dump"]).open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != backup["sha256"]:
            raise ValueError("repair_backup_hash_differs")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("repair_requires_candidate")
    repo = IngestionRepository(engine, DockerVolumeBlobStore())
    with requests.Session(impersonate="chrome") as client:
        snapshot, raw, status = capture_http(
            repo,
            client=client,
            url=URL,
            series_key="listing_transfer_review_v1",
            subject_key="PSKY_SKYD",
        )
    body = " ".join(BeautifulSoup(raw.payload, "html.parser").stripped_strings)
    if status != 200 or not all(
        x in body for x in ("PSKY", "SKYD", "October 6, 2026", "NASDAQ", "NYSE")
    ):
        raise ValueError("official_transfer_evidence_not_verified")
    proof = dict(
        source_url=URL,
        snapshot_id=str(snapshot),
        content_hash=hashlib.sha256(raw.payload).hexdigest(),
        effective_from="2026-10-06",
        from_symbol="PSKY",
        to_symbol="SKYD",
        reason="official_primary_listing_transfer_and_rename",
        retrospective=True,
    )
    with engine.begin() as c:
        rows = [
            dict(r)
            for r in c.execute(
                text("SELECT * FROM catalog.listing WHERE listing_sid IN (:old,:new) FOR UPDATE"),
                dict(old=OLD, new=NEW),
            ).mappings()
        ]
        if (
            len(rows) != 2
            or {str(r["security_sid"]) for r in rows} != {SID}
            or {r["venue_mic"] for r in rows} != {"XNAS", "XNYS"}
        ):
            raise ValueError("reviewed_listing_identity_differs")
        prior = (
            c.execute(
                text(
                    "SELECT * FROM catalog.listing_transition WHERE security_sid=:sid AND "
                    "effective_from=:day"
                ),
                dict(sid=SID, day=date(2026, 10, 6)),
            )
            .mappings()
            .first()
        )
        if prior:
            if str(prior["from_listing_sid"]) != OLD or str(prior["to_listing_sid"]) != NEW:
                raise ValueError("reviewed_transfer_conflicts")
        else:
            c.execute(
                text(
                    "INSERT INTO catalog.listing_transition "
                    "(security_sid,from_listing_sid,to_listing_sid,effective_from,"
                    "known_at,source_snapshot_id,evidence_document) "
                    "VALUES(:sid,:old,:new,:day,:known,:source,CAST(:proof AS jsonb))"
                ),
                dict(
                    sid=SID,
                    old=OLD,
                    new=NEW,
                    day=date(2026, 10, 6),
                    known=raw.fetched_at,
                    source=snapshot,
                    proof=json.dumps(proof),
                ),
            )
        if next(r for r in rows if str(r["listing_sid"]) == NEW)["valid_from"] not in (
            date(2026, 10, 5),
            date(2026, 10, 6),
        ):
            raise ValueError("unexpected_new_listing_boundary")
        # catalog rows are immutable observations. The authoritative transition
        # supplies the actual effective date to history and acquisition readers.
        # Never disable immutability or rewrite prior identifier evidence.
    (OUT / "listing-migration.json").write_text(
        json.dumps(dict(before=rows, evidence=proof), default=str, indent=2), encoding="utf-8"
    )
    print("Reviewed PSKY/SKYD transition recorded; historical prices preserved.")


if __name__ == "__main__":
    main()
