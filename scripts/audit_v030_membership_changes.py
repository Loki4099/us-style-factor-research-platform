"""Archive official evidence and stage interval corrections without activating a release."""

import argparse
import json
import time
import uuid
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from curl_cffi import requests
from sqlalchemy import create_engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.membership import (
    SymbolEvidence,
    correct_intervals,
    parse_sp500_changes,
    resolve_event_identity,
)
from style_rotation.data.ingestion.providers import capture_http
from style_rotation.data.ingestion.repository import IngestionRepository

SOURCES = (
    "https://press.spglobal.com/2026-07-31-Ferguson-Enterprises-Set-to-Join-S-P-500-and-ADI-Global-Distribution-to-Join-S-P-SmallCap-600",
    "https://press.spglobal.com/2026-08-13-Reddit-Set-to-Join-S-P-500-and-Sun-Communities-to-Join-S-P-MidCap-400",
    "https://press.spglobal.com/2026-09-04-Bloom-Energy,-Illumina,-and-Everpure-Set-to-Join-S-P-500-Others-to-Join-S-P-100,-S-P-MidCap-400,-and-S-P-SmallCap-600",
)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--replay", action="store_true")
    parser.add_argument("--persist-events", action="store_true")
    parser.add_argument("--discovered", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    report_path = (
        root
        / "reports/v0.30/p1"
        / (
            "membership-discovered-corrections-20260930.json"
            if args.discovered
            else "membership-corrections-20260930.json"
        )
    )
    sources = (
        json.loads(
            (root / "reports/v0.30/p1/membership-source-discovery-20260930.json").read_bytes()
        )["candidate_urls"]
        if args.discovered
        else SOURCES
    )
    prior = json.loads(report_path.read_bytes()) if args.replay else None
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    repo = IngestionRepository(engine, DockerVolumeBlobStore())
    pool = AssetPoolService(engine).resolve(
        profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
    )
    evidence, staged = [], []
    with requests.Session(impersonate="chrome") as client:
        for url in sources:
            if prior is not None:
                item = dict(next(x for x in prior["sources"] if x["source_url"] == url))
                item.pop("failure", None)
                sid, status = item["snapshot_id"], item["http_status"]
                with engine.connect() as c:
                    digest = c.scalar(
                        text(
                            "SELECT content_hash FROM data.source_snapshot_blob "
                            "WHERE snapshot_id=:sid AND ordinal=0"
                        ),
                        dict(sid=sid),
                    )
                payload = repo.lake.read(digest)
            else:
                sid, raw, status = capture_http(
                    repo,
                    client=client,
                    url=url,
                    series_key="spglobal_membership_announcements_v1",
                    subject_key="sp500",
                )
                item = dict(
                    source_url=url,
                    snapshot_id=str(sid),
                    http_status=status,
                    observed_at=raw.fetched_at.isoformat(),
                )
                payload = raw.payload
            evidence.append(item)
            try:
                if status != 200:
                    raise ValueError("membership_source_http_failure")
                events = parse_sp500_changes(payload, source_url=url)
                item["event_count"] = len(events)
                if args.persist_events:
                    with engine.begin() as c:
                        content_hash = c.scalar(
                            text(
                                "SELECT content_hash FROM data.source_snapshot_blob "
                                "WHERE snapshot_id=:sid AND ordinal=0"
                            ),
                            dict(sid=sid),
                        )
                        repo.lake.read(content_hash)  # Verify bytes before recording parsed facts.
                        for parsed in events:
                            fingerprint = sha256_hexdigest(
                                dict(
                                    event=asdict(parsed),
                                    content_hash=content_hash,
                                    parser="spglobal-v1",
                                    universe=str(pool.universe_definition_id),
                                )
                            )
                            c.execute(
                                text("""INSERT INTO data.membership_change_event
                                (event_id,universe_definition_id,snapshot_id,content_hash,parser_version,
                                 source_url,published_date,effective_date,action,source_symbol,company_name,
                                 first_observed_at,event_fingerprint)
                                VALUES (:id,:universe,:snapshot,:hash,'spglobal-v1',:url,:published,
                                        :effective,:action,:symbol,:company,:observed,:fingerprint)
                                ON CONFLICT(event_fingerprint) DO NOTHING"""),
                                dict(
                                    id=uuid.uuid5(uuid.NAMESPACE_URL, fingerprint),
                                    universe=pool.universe_definition_id,
                                    snapshot=sid,
                                    hash=content_hash,
                                    url=parsed.source_url,
                                    published=parsed.published_date,
                                    effective=parsed.effective_date,
                                    action=parsed.action,
                                    symbol=parsed.symbol,
                                    company=parsed.company,
                                    observed=item["observed_at"],
                                    fingerprint=fingerprint,
                                ),
                            )
                    item["events_persisted"] = True
                for event in events:
                    entry = dict(
                        event=asdict(event), snapshot_id=str(sid), status="identity_unresolved"
                    )
                    staged.append(entry)
                    with engine.connect() as c:
                        identifiers = list(
                            c.execute(
                                text(
                                    "SELECT security_sid,identifier_value,identifier_type,"
                                    "valid_from,valid_to "
                                    "FROM catalog.identifier_interval "
                                    "WHERE identifier_value=:symbol"
                                ),
                                dict(symbol=event.symbol),
                            ).mappings()
                        )
                        resolution = resolve_event_identity(
                            event.symbol,
                            event.effective_date,
                            tuple(
                                SymbolEvidence(
                                    str(i["security_sid"]),
                                    i["identifier_value"],
                                    i["identifier_type"],
                                    i["valid_from"],
                                    i["valid_to"],
                                )
                                for i in identifiers
                            ),
                        )
                        entry["identity_status"] = resolution.status
                        entry["identity_evidence"] = [dict(i) for i in identifiers]
                        if resolution.security_sid is None:
                            entry["status"] = resolution.status
                            continue
                        security = (
                            c.execute(
                                text(
                                    "SELECT security_sid,name FROM catalog.security "
                                    "WHERE security_sid=:sid"
                                ),
                                dict(sid=resolution.security_sid),
                            )
                            .mappings()
                            .one()
                        )
                        old = tuple(
                            (r[0], r[1])
                            for r in c.execute(
                                text(
                                    "SELECT effective_from,effective_to FROM "
                                    "data.universe_membership_interval "
                                    "WHERE membership_revision_id=:revision "
                                    "AND security_sid=:sid ORDER BY effective_from"
                                ),
                                dict(
                                    revision=pool.membership_revision_id,
                                    sid=security["security_sid"],
                                ),
                            )
                        )
                    entry.update(
                        candidate_security_sid=str(security["security_sid"]),
                        candidate_name=security["name"],
                        before=old,
                    )
                    try:
                        corrected = correct_intervals(old, (event,))
                        entry.update(
                            after=corrected,
                            status="correction_proposed_identity_review_required"
                            if corrected != old
                            else "already_reflected",
                        )
                    except ValueError as error:
                        entry.update(status="conflict", reason=str(error))
            except (ValueError, UnicodeError) as error:
                item["failure"] = str(error)
            time.sleep(1)
    report = dict(
        checked_at=datetime.now(UTC),
        base_membership_revision=str(pool.membership_revision_id),
        sources=evidence,
        events=staged,
        source_scan_complete=False,
        coverage_advanced=False,
        release_activated=False,
        identity_policy="dated_identifier_resolution_with_retrospective_and_hint_disclosure",
    )
    target = report_path
    target.write_text(
        json.dumps(report, default=str, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            dict(sources=len(evidence), events=len(staged), report=str(target), activated=False)
        )
    )
    engine.dispose()


if __name__ == "__main__":
    main()
