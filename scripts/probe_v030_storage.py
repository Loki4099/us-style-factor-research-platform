"""Bounded P1-1 storage pilot: capture US/CN raw directly to the container lake.

Only a US sample is normalized here. No dataset publication or active head change.
"""

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

import httpx
from curl_cffi.requests import Session
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.providers import capture_http, parse_yahoo_facts
from style_rotation.data.ingestion.repository import IngestionRepository

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from refresh_v024_production_asset_pool import _target_calendar  # noqa: E402


def main():
    cfg = json.loads((ROOT / "deployment/active-runtime.json").read_bytes())
    engine = create_engine(
        make_url(cfg["database_url"]).set(database="style_rotation_v030_candidate")
    )
    repo = IngestionRepository(engine, DockerVolumeBlobStore())
    now = datetime.now(UTC)
    target, _ = _target_calendar(now, None, market_key="US")
    start = target - timedelta(days=40)
    end = target + timedelta(days=1)
    with engine.connect() as c:
        listing = c.scalar(
            text(
                "SELECT l.listing_sid FROM catalog.listing l "
                "JOIN catalog.security s USING(security_sid) "
                "WHERE s.security_key='v024:spy' ORDER BY valid_from DESC LIMIT 1"
            )
        )
        dataset = "market_daily_bar"
    source = "yahoo_chart_daily_v030"
    repo.register_source(source, "yahoo_chart", dataset, "raw-first-v1")

    def period(d):
        return int(datetime.combine(d, datetime.min.time(), tzinfo=UTC).timestamp())

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{quote('SPY')}?period1={period(start)}&period2={period(end)}&interval=1d&events=div%2Csplits%2CcapitalGains&includeAdjustedClose=true"
    results = []
    with Session(impersonate="chrome") as client:
        sid, raw, status = capture_http(
            repo, client=client, url=url, series_key=source, subject_key="SPY"
        )
        item = {
            "subject": "SPY",
            "snapshot_id": str(sid),
            "http_status": status,
            "raw_bytes": len(raw.payload),
            "expected_session": str(target),
        }
        if status == 200:
            bars, actions = parse_yahoo_facts(
                raw.payload, listing_sid=listing, symbol="SPY", start=start, end_exclusive=end
            )
            ids = repo.append_bars(
                bars, source_key=source, snapshot_id=sid, parser_version="yahoo-quotes-v1"
            )
            aids = [
                repo.append_action(
                    a,
                    source_key=source,
                    snapshot_id=sid,
                    parser_version="yahoo-events-v1",
                    evidence={"basis": "provider event; not assumed historical PIT"},
                )
                for a in actions
            ]
            item.update(
                bars=len(ids),
                actions=len(aids),
                latest_session=str(max(b.session_date for b in bars)),
                status="normalized_candidate_only",
            )
        else:
            item["status"] = "raw_saved_http_failure"
        results.append(item)
    with httpx.Client(
        follow_redirects=True, headers={"User-Agent": "MigratoryBird/0.30"}
    ) as client:
        for role, url in [
            (
                "history",
                "https://finance.sina.com.cn/realstock/company/sh510300/hisdata_klc2/klc_kl.js",
            ),
            ("actions", "https://finance.sina.com.cn/realstock/company/sh510300/hfq.js"),
        ]:
            sid, raw, status = capture_http(
                repo, client=client, url=url, series_key="sina_" + role, subject_key="SH510300"
            )
            results.append(
                {
                    "subject": "SH510300",
                    "role": role,
                    "snapshot_id": str(sid),
                    "http_status": status,
                    "raw_bytes": len(raw.payload),
                    "status": "raw_saved_unprocessed",
                }
            )
    report = {
        "checked_at": now.isoformat(),
        "status": "storage_pilot",
        "production_published": False,
        "results": results,
        "lake_reconciliation": repo.reconcile(),
    }
    (ROOT / "reports/v0.30/p1/storage-pilot.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report))


if __name__ == "__main__":
    main()
