"""Bounded raw-first backfill from the reviewed member-price gap audit; no head publication."""

import argparse
import json
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from curl_cffi import requests
from sqlalchemy import create_engine, text

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.providers import capture_http, parse_yahoo_facts
from style_rotation.data.ingestion.repository import IngestionRepository


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--tail-audit", action="store_true")
    mode.add_argument("--holding-audit", action="store_true")
    parser.add_argument("--symbol", action="append")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report_path = (
        root
        / "reports/v0.30/p1"
        / (
            "holding-tail-backfill-20260930.json"
            if args.holding_audit
            else "research-tail-backfill-20260930.json"
            if args.tail_audit
            else "member-price-backfill-20260930.json"
        )
    )
    previous = json.loads(report_path.read_bytes()) if args.replay else None
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    audit = json.loads(
        (
            root
            / "reports/v0.30/p1"
            / (
                "historical-state-plan-20260930.json"
                if args.holding_audit
                else "research-tail-preflight-20260930.json"
                if args.tail_audit
                else "member-price-gaps-20260930.json"
            )
        ).read_bytes()
    )
    if args.holding_audit:
        assets = {}
        for row in audit["coverage"]["missing"]:
            assets.setdefault(row["security_sid"], []).append(row["session_date"])
        audit = dict(
            reads=[],
            assets=[dict(security_sid=sid, missing_sessions=days) for sid, days in assets.items()],
        )
    if any(x.get("status") == "blocked" for x in audit["reads"]):
        raise ValueError("resolve_existing_file_read_errors_before_network_backfill")
    engine = create_engine(cfg["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_database_required")
    if args.holding_audit and previous is not None:
        from style_rotation.data.calendar import XNYSCalendarGenerator

        audit["assets"] = []
        with engine.connect() as c:
            for record in previous["results"]:
                security = c.scalar(
                    text("SELECT subject_key FROM data.source_snapshot WHERE snapshot_id=:id"),
                    dict(id=record["snapshot_id"]),
                )
                lo = date.fromisoformat(record["requested_start"]) + timedelta(days=20)
                hi = date.fromisoformat(record["requested_end_exclusive"]) - timedelta(days=1)
                audit["assets"].append(
                    dict(
                        security_sid=security,
                        symbol=record["symbol"],
                        missing_sessions=[
                            str(s.session_date)
                            for s in XNYSCalendarGenerator().generate(lo, hi).sessions
                        ],
                    )
                )
    if not audit["assets"]:
        print(json.dumps(dict(status="no_new_gaps", prior_report_preserved=report_path.exists())))
        engine.dispose()
        return
    repo = IngestionRepository(engine, DockerVolumeBlobStore())
    source = "yahoo_chart_member_gap_v1"
    repo.register_source(source, "yahoo_yfinance", "market_daily_bar", "yahoo-chart-v1")
    outputs = []
    with requests.Session(impersonate="chrome") as client:
        for asset in audit["assets"]:
            if not asset["missing_sessions"]:
                continue
            if "symbol" not in asset:
                with engine.connect() as c:
                    symbols = set(
                        c.execute(
                            text(
                                "SELECT identifier_value FROM catalog.identifier_interval "
                                "WHERE security_sid=:sid AND identifier_type IN "
                                "('acquisition_symbol_hint','acquisition_symbol_current','provider_symbol')"
                            ),
                            dict(sid=asset["security_sid"]),
                        ).scalars()
                    )
                if len(symbols) != 1:
                    raise ValueError("backfill_symbol_requires_unambiguous_identity")
                asset["symbol"] = symbols.pop()
            if args.symbol and asset["symbol"] not in args.symbol:
                continue
            missing = {date.fromisoformat(d) for d in asset["missing_sessions"]}
            start, end = min(missing), max(missing) + timedelta(days=1)
            if args.holding_audit:
                # Include overlap for coordinate validation; never concatenate
                # a new provider coordinate based solely on matching symbols.
                start -= timedelta(days=20)
            if (end - start).days > 100:
                raise ValueError("member_backfill_requires_bounded_window")
            with engine.connect() as c:
                listings = list(
                    c.execute(
                        text(
                            "SELECT listing_sid,currency FROM catalog.listing "
                            "WHERE security_sid=:sid AND venue_mic<>'UNRESOLVED' "
                            "AND (valid_from IS NULL OR valid_from<=:start) "
                            "AND (valid_to IS NULL OR valid_to>=:end)"
                        ),
                        dict(sid=asset["security_sid"], start=start, end=end),
                    ).mappings()
                )

            def stamp(d):
                return int(datetime.combine(d, datetime.min.time(), tzinfo=UTC).timestamp())

            url = (
                f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(asset['symbol'])}"
                f"?period1={stamp(start)}&period2={stamp(end)}&interval=1d"
                "&events=div%2Csplits%2CcapitalGains&includeAdjustedClose=true"
            )
            output = dict(
                symbol=asset["symbol"], requested_start=start, requested_end_exclusive=end
            )
            outputs.append(output)
            try:
                if previous is not None:
                    old = next(x for x in previous["results"] if x["symbol"] == asset["symbol"])
                    if old["requested_start"] != str(start) or old[
                        "requested_end_exclusive"
                    ] != str(end):
                        raise ValueError("replay_request_window_differs")
                    sid, status = old["snapshot_id"], old["http_status"]
                    with engine.connect() as c:
                        digest = c.scalar(
                            text(
                                "SELECT content_hash FROM data.source_snapshot "
                                "WHERE snapshot_id=:id"
                            ),
                            dict(id=sid),
                        )
                    payload = repo.lake.read(digest)
                else:
                    sid, raw, status = capture_http(
                        repo,
                        client=client,
                        url=url,
                        series_key=source,
                        subject_key=asset["security_sid"],
                    )
                    payload = raw.payload
                output.update(snapshot_id=str(sid), http_status=status)
                if status != 200:
                    output["status"] = "provider_unavailable"
                    continue
                chart = json.loads(payload).get("chart", {})
                results = chart.get("result") or []
                if chart.get("error") or not results or not results[0].get("timestamp"):
                    output["status"] = "provider_no_price_rows"
                    continue
                if len(listings) != 1:
                    output["status"] = "raw_saved_listing_identity_unresolved"
                    continue
                listing = listings[0]
                bars, actions = parse_yahoo_facts(
                    payload,
                    listing_sid=listing["listing_sid"],
                    symbol=asset["symbol"],
                    start=start,
                    end_exclusive=end,
                )
                if not missing <= {b.session_date for b in bars}:
                    raise ValueError("provider_response_still_has_missing_sessions")
                if any(b.currency != listing["currency"] for b in bars):
                    raise ValueError("provider_currency_differs_from_listing")
                with engine.begin() as connection:
                    batch = IngestionRepository(connection, repo.lake)
                    inserted = batch.append_bars(
                        bars, source_key=source, snapshot_id=sid, parser_version="yahoo-chart-v1"
                    )
                    batch.append_actions(
                        tuple(actions),
                        source_key=source,
                        snapshot_id=sid,
                        parser_version="yahoo-chart-v1",
                        evidence={"request_url": url},
                    )
                output.update(
                    status="normalized_facts_saved", bars=len(inserted), actions=len(actions)
                )
            except Exception as error:
                output.update(status="blocked", failure=type(error).__name__)
            finally:
                time.sleep(1)
    if previous is not None:
        merged = {item["symbol"]: item for item in previous["results"]}
        merged.update({item["symbol"]: item for item in outputs})
        outputs = list(merged.values())
    report = dict(checked_at=datetime.now(UTC), results=outputs, release_activated=False)
    report_path.write_text(json.dumps(report, default=str, indent=2), encoding="utf-8")
    print(json.dumps(outputs, default=str))
    engine.dispose()


if __name__ == "__main__":
    main()
