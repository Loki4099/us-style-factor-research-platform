"""Read every dated article in the archived window, retaining raw evidence and review blockers."""

import json
import time
from datetime import UTC, date, datetime
from pathlib import Path

from curl_cffi import requests
from sqlalchemy import create_engine, text

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.membership_discovery import (
    apply_narrative_review,
    discover_archive,
    inspect_membership_article,
)
from style_rotation.data.ingestion.providers import capture_http
from style_rotation.data.ingestion.repository import IngestionRepository


def main():
    root = Path(__file__).resolve().parents[1]
    reports = root / "reports/v0.30/p1"
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    lake = DockerVolumeBlobStore()
    repo = IngestionRepository(engine, lake)
    discovery = json.loads((reports / "membership-source-discovery-20260930.json").read_bytes())

    def read_snapshot(sid):
        with engine.connect() as c:
            digest = c.scalar(
                text("SELECT content_hash FROM data.source_snapshot WHERE snapshot_id=:id"),
                dict(id=sid),
            )
        return lake.read(digest), digest

    payload, _ = read_snapshot(discovery["snapshot_id"])
    window = discover_archive(payload, date(2026, 6, 1), date(2026, 9, 30))
    path = reports / "membership-full-scan-20260930.json"
    cache = {
        x["source_url"]: x
        for x in json.loads(
            (reports / "membership-discovered-corrections-20260930.json").read_bytes()
        )["sources"]
    }
    known_counts = {url: item["event_count"] for url, item in cache.items()}
    if path.exists():
        cache.update({x["source_url"]: x for x in json.loads(path.read_bytes())["articles"]})
    review_path = reports / "membership-narrative-reviews-20260930.json"
    reviews = (
        {r["source_url"]: r for r in json.loads(review_path.read_bytes())["reviews"]}
        if review_path.exists()
        else {}
    )
    results = []
    with requests.Session(impersonate="chrome") as client:
        for url in window["article_urls"]:
            item = dict(source_url=url)
            try:
                if url in cache and cache[url].get("snapshot_id"):
                    prior = cache[url]
                    item.update(
                        snapshot_id=prior["snapshot_id"],
                        http_status=prior["http_status"],
                        observed_at=prior["observed_at"],
                    )
                    raw_payload, digest = read_snapshot(item["snapshot_id"])
                else:
                    sid, raw, status = capture_http(
                        repo,
                        client=client,
                        url=url,
                        series_key="spglobal_membership_announcements_v1",
                        subject_key="sp500",
                    )
                    item.update(
                        snapshot_id=str(sid),
                        http_status=status,
                        observed_at=raw.fetched_at.isoformat(),
                    )
                    raw_payload, digest = read_snapshot(sid)
                    time.sleep(1)
                item["content_hash"] = digest
                if item["http_status"] != 200:
                    raise ValueError("membership_article_http_failure")
                item.update(inspect_membership_article(raw_payload, url))
                if url in known_counts and len(item["events"]) != known_counts[url]:
                    raise ValueError("membership_known_article_event_count_changed")
            except (ValueError, OSError, UnicodeError) as error:
                item.update(status="blocked", failure=str(error).splitlines()[0][:200])
            item = apply_narrative_review(item, reviews.get(url))
            results.append(item)
            report = dict(
                checked_at=datetime.now(UTC),
                archive_snapshot_id=discovery["snapshot_id"],
                expected_articles=len(window["article_urls"]),
                articles=results,
                all_archive_articles_scanned=len(results) == len(window["article_urls"]),
                reviewed_archive_window_complete=(
                    len(results) == len(window["article_urls"])
                    and window["earliest_article"] <= "2026-06-01"
                    and all(
                        r["status"]
                        in {
                            "explicit_events",
                            "no_sp500_reference",
                            "reviewed_no_sp500_membership_change",
                        }
                        for r in results
                    )
                ),
                scope_start="2026-06-01",
                scope_end="2026-09-30",
                membership_history_complete=False,
            )
            path.write_text(
                json.dumps(report, default=str, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if len(results) % 5 == 0:
                print(f"Scanned {len(results)}/{len(window['article_urls'])}", flush=True)
    print(
        json.dumps(
            dict(
                articles=len(results),
                events=sum(len(r.get("events", [])) for r in results),
                review=[
                    r["source_url"] for r in results if r["status"] == "narrative_review_required"
                ],
                blocked=[r["source_url"] for r in results if r["status"] == "blocked"],
            )
        ),
        flush=True,
    )
    engine.dispose()


if __name__ == "__main__":
    main()
