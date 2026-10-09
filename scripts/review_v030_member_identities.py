"""Corroborate proposed identities using official events and raw provider issuer names.

This is retrospective evidence, not historical first-seen or proof of tradability.
"""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from curl_cffi import requests
from sqlalchemy import create_engine, text

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.membership import issuer_names_agree, parse_sp500_changes
from style_rotation.data.ingestion.providers import capture_http
from style_rotation.data.ingestion.repository import IngestionRepository


def main():
    root = Path(__file__).resolve().parents[1]
    reports = root / "reports/v0.30/p1"
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    lake = DockerVolumeBlobStore()
    repo = IngestionRepository(engine, lake)
    changes = json.loads((reports / "membership-corrections-20260930.json").read_bytes())
    path = reports / "membership-identity-review-20260930.json"
    prior = (
        {r["symbol"]: r for r in json.loads(path.read_bytes())["reviews"]} if path.exists() else {}
    )
    backfill = {
        r["symbol"]: r
        for r in json.loads((reports / "member-price-backfill-20260930.json").read_bytes())[
            "results"
        ]
    }
    cache = {}

    def snapshot(sid):
        with engine.connect() as c:
            row = (
                c.execute(
                    text(
                        "SELECT snapshot_id,content_hash,fetched_at FROM data.source_snapshot "
                        "WHERE snapshot_id=:id"
                    ),
                    dict(id=sid),
                )
                .mappings()
                .one()
            )
        if row["content_hash"] not in cache:
            cache[row["content_hash"]] = lake.read(row["content_hash"])
        return row, cache[row["content_hash"]]

    results = []
    with requests.Session(impersonate="chrome") as client:
        for item in changes["events"]:
            event = item["event"]
            symbol, sid = event["symbol"], item["candidate_security_sid"]
            source, raw = snapshot(item["snapshot_id"])
            parsed = [asdict(e) for e in parse_sp500_changes(raw, source_url=event["source_url"])]
            assert any(
                e["symbol"] == symbol
                and str(e["effective_date"]) == event["effective_date"]
                and e["action"] == event["action"]
                for e in parsed
            )
            with engine.connect() as c:
                candidates = set(
                    str(x)
                    for x in c.execute(
                        text(
                            "SELECT security_sid FROM "
                            "catalog.identifier_interval WHERE identifier_value=:symbol "
                            "AND identifier_type IN "
                            "('provider_symbol','acquisition_symbol_current','acquisition_symbol_hint')"
                        ),
                        dict(symbol=symbol),
                    ).scalars()
                )
            row = dict(
                symbol=symbol,
                security_sid=sid,
                event=event,
                official_snapshot_id=str(source["snapshot_id"]),
                official_hash=source["content_hash"],
            )
            if candidates != {sid}:
                row["status"] = "ambiguous_identity"
                results.append(row)
                continue
            raw_id = prior.get(symbol, {}).get("provider_snapshot_id") or backfill.get(
                symbol, {}
            ).get("snapshot_id")
            if raw_id is None:
                raw_id, _, status = capture_http(
                    repo,
                    client=client,
                    url=f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}?range=1d&interval=1d",
                    series_key="yahoo_issuer_identity_review_v1",
                    subject_key=sid,
                )
                if status != 200:
                    row.update(status="provider_unavailable", provider_snapshot_id=str(raw_id))
                    results.append(row)
                    continue
            metadata, payload = snapshot(raw_id)
            chart = json.loads(payload).get("chart", {}).get("result") or []
            meta = chart[0].get("meta", {}) if chart else {}
            name = meta.get("longName", "")
            matched = meta.get("symbol") == symbol and issuer_names_agree(event["company"], name)
            row.update(
                provider_snapshot_id=str(raw_id),
                provider_hash=metadata["content_hash"],
                provider_observed_at=metadata["fetched_at"],
                provider_symbol=meta.get("symbol"),
                provider_name=name,
                status="corroborated_for_retrospective_reconstruction"
                if matched
                else "issuer_name_requires_review",
                historical_first_seen_proven=False,
                tradability_proven=False,
            )
            results.append(row)
    report = dict(
        reviewed_at=datetime.now(UTC),
        base_membership_revision=changes["base_membership_revision"],
        reviews=results,
        catalog_changed=False,
        membership_activated=False,
    )
    path.write_text(json.dumps(report, default=str, indent=2), encoding="utf-8")
    print(json.dumps([(r["symbol"], r["status"]) for r in results]))
    engine.dispose()


if __name__ == "__main__":
    main()
