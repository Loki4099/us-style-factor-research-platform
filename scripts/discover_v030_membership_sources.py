"""Archive the official source index and discover new membership audit candidates."""

import json
from datetime import date
from pathlib import Path

from curl_cffi import requests
from sqlalchemy import create_engine

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.membership_discovery import discover_archive
from style_rotation.data.ingestion.providers import capture_http
from style_rotation.data.ingestion.repository import IngestionRepository


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    repo = IngestionRepository(engine, DockerVolumeBlobStore())
    url = "https://press.spglobal.com/index.php?category=784&l=100&s=2429"
    with requests.Session(impersonate="chrome") as client:
        sid, raw, status = capture_http(
            repo,
            client=client,
            url=url,
            series_key="spglobal_membership_archive_v1",
            subject_key="sp500",
        )
    if status != 200:
        raise ValueError("membership_archive_http_failure")
    report = discover_archive(raw.payload, date(2026, 6, 1), date(2026, 9, 30))
    report.update(snapshot_id=str(sid), source_url=url, observed_at=raw.fetched_at.isoformat())
    path = root / "reports/v0.30/p1/membership-source-discovery-20260930.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))
    engine.dispose()


if __name__ == "__main__":
    main()
