"""Capture official transfer evidence and register two reviewed listing transitions."""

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
from style_rotation.persistence.v030_migration import upgrade_candidate


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    upgrade_candidate(cfg["database_url"])
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    repo = IngestionRepository(engine, DockerVolumeBlobStore())
    specs = [
        dict(
            symbol="WMT",
            sid="8ef4e083-b1f1-5963-8907-843ee6ffc75c",
            old="81142a7c-07bd-55a7-bfce-78f42e4defee",
            new="1a2933cc-8b6b-54ba-b332-6e8064025fa9",
            effective="2025-12-09",
            date_text="December 9",
            url="https://www.nasdaqtrader.com/TraderNews.aspx?id=DTN2025-35",
        ),
        dict(
            symbol="KHC",
            sid="9499af42-10ec-5532-817e-c375c6193d3c",
            old="28d3d323-2aac-5ccc-bb46-68cb56993d92",
            new="7251401b-5121-52bf-a603-e5f96c38177e",
            effective="2026-09-14",
            date_text="September 14, 2026",
            url="https://www.sec.gov/Archives/edgar/data/1637459/000163745926000057/khc-20260824.htm",
        ),
    ]
    records = []
    with requests.Session(impersonate="chrome") as client:
        for item in specs:
            snapshot, raw, status = capture_http(
                repo,
                client=client,
                url=item["url"],
                series_key="listing_transfer_review_v1",
                subject_key=item["symbol"],
            )
            content = " ".join(BeautifulSoup(raw.payload, "html.parser").stripped_strings)
            if status != 200 or item["date_text"] not in content or item["symbol"] not in content:
                raise ValueError("listing_transition_source_not_verified:" + item["symbol"])
            evidence = dict(
                **item,
                snapshot_id=str(snapshot),
                content_hash=hashlib.sha256(raw.payload).hexdigest(),
                status=status,
                observed_at=raw.fetched_at.isoformat(),
                basis=(
                    "official_transfer_notice; retrospective identity continuity; "
                    "not strict historical PIT"
                ),
            )
            with engine.begin() as c:
                listings = list(
                    c.execute(
                        text(
                            "SELECT listing_sid,security_sid,market_key,currency "
                            "FROM catalog.listing WHERE listing_sid IN (:old,:new)"
                        ),
                        item,
                    ).mappings()
                )
                assert len(listings) == 2 and {str(r["security_sid"]) for r in listings} == {
                    item["sid"]
                }
                assert len({(r["market_key"], r["currency"]) for r in listings}) == 1
                previous = (
                    c.execute(
                        text(
                            "SELECT * FROM catalog.listing_transition "
                            "WHERE security_sid=:sid AND effective_from=:day"
                        ),
                        dict(sid=item["sid"], day=date.fromisoformat(item["effective"])),
                    )
                    .mappings()
                    .first()
                )
                if previous:
                    assert (
                        str(previous["from_listing_sid"]) == item["old"]
                        and str(previous["to_listing_sid"]) == item["new"]
                    )
                    evidence["reused"] = True
                else:
                    c.execute(
                        text("""INSERT INTO catalog.listing_transition
                        (security_sid,from_listing_sid,to_listing_sid,effective_from,known_at,source_snapshot_id,evidence_document)
                        VALUES(:sid,:old,:new,:day,:known,:snapshot,CAST(:evidence AS jsonb))"""),
                        dict(
                            **item,
                            day=date.fromisoformat(item["effective"]),
                            known=raw.fetched_at,
                            snapshot=snapshot,
                            evidence=json.dumps(evidence),
                        ),
                    )
            records.append(evidence)
    (root / "reports/v0.30/p1/listing-transition-review-20260930.json").write_text(
        json.dumps(records, indent=2), encoding="utf-8"
    )
    print(json.dumps(records))
    engine.dispose()


if __name__ == "__main__":
    main()
