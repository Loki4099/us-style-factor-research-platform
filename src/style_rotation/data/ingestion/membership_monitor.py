"""Automatic official membership evidence capture, independent of market publication.

Discovery/parsed events are not a reviewed membership release. No dated report
files or current constituent set are used to manufacture historical coverage.
"""

from datetime import UTC, date, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.membership_discovery import (
    ArticleBody,
    apply_narrative_review,
    discover_archive,
    inspect_membership_article,
)
from style_rotation.data.ingestion.providers import capture_http

ARCHIVE_URL = "https://press.spglobal.com/index.php?category=784&l=100&s=2429"
PARSER = "spglobal-body-v1"


def persist_events(engine, lake, universe, item):
    """Bind parsed facts to exact raw bytes; repeated polling does not duplicate facts."""
    with engine.begin() as c:
        source = (
            c.execute(
                text(
                    "SELECT content_hash,fetched_at FROM data.source_snapshot WHERE snapshot_id=:id"
                ),
                dict(id=item["snapshot_id"]),
            )
            .mappings()
            .one()
        )
        if source["content_hash"] != item["content_hash"]:
            raise ValueError("membership_monitor_snapshot_hash_differs")
        lake.read(source["content_hash"])
        for event in item.get("events", ()):
            fp = sha256_hexdigest(
                dict(
                    event=event,
                    content_hash=source["content_hash"],
                    parser=PARSER,
                    universe=str(universe),
                )
            )
            c.execute(
                text("""INSERT INTO data.membership_change_event
                (event_id,universe_definition_id,snapshot_id,content_hash,parser_version,
                 source_url,published_date,effective_date,action,source_symbol,company_name,
                 first_observed_at,event_fingerprint)
                VALUES (:id,:universe,:snapshot,:hash,:parser,:url,:published,:effective,
                        :action,:symbol,:company,:observed,:fp)
                ON CONFLICT(event_fingerprint) DO NOTHING"""),
                dict(
                    id=uuid5(NAMESPACE_URL, fp),
                    universe=universe,
                    snapshot=item["snapshot_id"],
                    hash=source["content_hash"],
                    parser=PARSER,
                    url=event["source_url"],
                    published=event["published_date"],
                    effective=event["effective_date"],
                    action=event["action"],
                    symbol=event["symbol"],
                    company=event["company"],
                    observed=source["fetched_at"],
                    fp=fp,
                ),
            )


def scan_membership(engine, universe, start, end, *, stop=None, client=None, lake=None):
    from curl_cffi import requests

    from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
    from style_rotation.data.ingestion.repository import IngestionRepository

    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("membership_monitor_requires_candidate")
    if start > end:
        raise ValueError("membership_monitor_window_reversed")
    lake = lake or DockerVolumeBlobStore()
    repo = IngestionRepository(engine, lake)
    owned = client is None
    client = client or requests.Session(impersonate="chrome")

    def capture(url, series):
        if stop is not None and stop.is_set():
            raise RuntimeError("membership_monitor_stopped")
        # Raw payloads are content addressed. Reuse recent successful bytes only;
        # re-fetch daily so a corrected official article is not cached forever.
        with engine.connect() as c:
            cached = (
                c.execute(
                    text(
                        "SELECT snapshot_id,content_hash,fetched_at FROM data.source_snapshot "
                        "WHERE series_key=:series AND request_parameters->>'url'=:url "
                        "AND response_metadata->>'http_status'='200' "
                        "AND fetched_at>now()-(:max_age * interval '1 second') "
                        "ORDER BY fetched_at DESC LIMIT 1"
                    ),
                    dict(
                        series=series,
                        url=url,
                        max_age=900 if series == "spglobal_membership_archive_v1" else 86400,
                    ),
                )
                .mappings()
                .first()
            )
        if cached:
            return dict(
                source_url=url,
                snapshot_id=str(cached["snapshot_id"]),
                content_hash=cached["content_hash"],
            ), lake.read(cached["content_hash"])
        sid, raw, status = capture_http(
            repo, client=client, url=url, series_key=series, subject_key="sp500"
        )
        if status != 200:
            raise ValueError("membership_monitor_http_failure")
        import hashlib

        return dict(
            source_url=url,
            snapshot_id=str(sid),
            content_hash=hashlib.sha256(raw.payload).hexdigest(),
        ), raw.payload

    try:
        archive, payload = capture(ARCHIVE_URL, "spglobal_membership_archive_v1")
        window = discover_archive(payload, start, end)
        archives = [archive]
        visited = {ARCHIVE_URL}
        urls = set(window["article_urls"])
        pending = list(window["archive_pages"])
        earliest = date.fromisoformat(window["earliest_article"])
        # Follow only pagination links actually present on the official archive.
        while earliest > start and pending and len(visited) < 24:
            page = pending.pop(0)
            if page in visited:
                continue
            visited.add(page)
            item, body = capture(page, "spglobal_membership_archive_v1")
            archives.append(item)
            older = discover_archive(body, start, end)
            earliest = min(earliest, date.fromisoformat(older["earliest_article"]))
            urls.update(older["article_urls"])
            pending.extend(p for p in older["archive_pages"] if p not in visited)
        articles = []
        for url in sorted(urls):  # Inspect all bodies, not headline candidates only.
            item, body = capture(url, "spglobal_membership_announcements_v1")
            try:
                item.update(inspect_membership_article(body, url))
                with engine.connect() as c:
                    review = c.scalar(
                        text(
                            "SELECT metadata_document FROM lineage.artifact "
                            "WHERE artifact_type='membership_article_review' "
                            "AND metadata_document->>'source_url'=:url "
                            "ORDER BY published_at DESC LIMIT 1"
                        ),
                        dict(url=url, hash=item["content_hash"]),
                    )
                if (
                    review
                    and item["status"] == "narrative_review_required"
                    and review["content_hash"] != item["content_hash"]
                    and same_article_body(lake.read(review["content_hash"]), body)
                ):
                    # The dynamic page wrapper changed, but the complete official
                    # article HTML is identical. Record the exact carry-forward proof.
                    review = {
                        **review,
                        "snapshot_id": item["snapshot_id"],
                        "content_hash": item["content_hash"],
                        "reviewed_at": datetime.now(UTC).isoformat(),
                        "carried_from_review_fingerprint": sha256_hexdigest(review),
                        "carry_policy": "identical_complete_article_body_v1",
                    }
                    record_article_review(engine, lake, review)
                item = apply_narrative_review(item, review)
                persist_events(engine, lake, universe, item)
            except (ValueError, UnicodeError) as error:
                item.update(status="blocked", failure=str(error)[:160], events=[])
            articles.append(item)
        return dict(
            policy="automatic_official_membership_discovery_v1",
            checked_at=datetime.now(UTC).isoformat(),
            scope_start=str(start),
            scope_end=str(end),
            archive=archive,
            archives=archives,
            earliest_article=str(earliest),
            archive_reaches_window_start=earliest <= start,
            articles=articles,
            event_count=sum(len(a.get("events", ())) for a in articles),
            review_required=sum(
                a["status"] in {"blocked", "narrative_review_required"} for a in articles
            ),
            membership_history_complete=False,
            membership_release_activated=False,
        )
    finally:
        if owned:
            client.close()


def monitor_window(coverage_end, today):
    # Retain a rolling overlap to detect revised and pre-announced future changes.
    return min(coverage_end, today) - timedelta(days=120), today


def record_article_review(engine, lake, review):
    """Migrate an explicit exact-byte review into durable lineage, not a runtime JSON file."""
    import json

    if review.get("decision") != "no_sp500_membership_change" or not review.get("reason"):
        raise ValueError("membership_article_review_invalid")
    reviewed_at = datetime.fromisoformat(review["reviewed_at"])
    if reviewed_at.tzinfo is None:
        raise ValueError("membership_article_review_time_requires_timezone")
    with engine.begin() as c:
        source = (
            c.execute(
                text(
                    "SELECT artifact_id,content_hash,request_parameters,fetched_at "
                    "FROM data.source_snapshot WHERE snapshot_id=:id"
                ),
                dict(id=review["snapshot_id"]),
            )
            .mappings()
            .one()
        )
        if (
            source["content_hash"] != review["content_hash"]
            or source["request_parameters"].get("url") != review["source_url"]
            or reviewed_at < source["fetched_at"]
        ):
            raise ValueError("membership_article_review_evidence_differs")
        item = inspect_membership_article(lake.read(source["content_hash"]), review["source_url"])
        if item["status"] != "narrative_review_required":
            raise ValueError("membership_article_review_cannot_override_explicit_events")
        fp = sha256_hexdigest(review)
        aid = uuid5(NAMESPACE_URL, "membership-article-review:" + fp)
        c.execute(
            text("""INSERT INTO lineage.artifact
            (artifact_id,artifact_type,artifact_key,semantic_fingerprint,content_hash,
             metadata_document,published_at)
            VALUES (:id,'membership_article_review',:key,:fp,:fp,CAST(:doc AS jsonb),:at)
            ON CONFLICT DO NOTHING"""),
            dict(
                id=aid,
                key="membership-article-review:" + fp,
                fp=fp,
                doc=json.dumps(review, default=str),
                at=reviewed_at,
            ),
        )
        c.execute(
            text("""INSERT INTO lineage.artifact_dependency
            (artifact_dependency_id,artifact_id,depends_on_artifact_id,role,ordinal)
            VALUES (:id,:artifact,:source,'reviewed_raw_article',0) ON CONFLICT DO NOTHING"""),
            dict(id=uuid5(aid, "source"), artifact=aid, source=source["artifact_id"]),
        )
    return str(aid)


def same_article_body(left, right):
    """Ignore only markup outside the complete official body, never article changes."""
    bodies = []
    for raw in (left, right):
        parser = ArticleBody()
        try:
            parser.feed(raw.decode("utf-8-sig"))
        except (ValueError, UnicodeError):
            return False
        if not parser.found or parser.depth or len(" ".join(parser.text)) < 100:
            return False
        bodies.append("".join(parser.parts))
    return bodies[0] == bodies[1]
