"""Persist exact-event identity reviews; never extrapolate a ticker or trading state."""

import json
from dataclasses import asdict
from datetime import datetime
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.membership import issuer_names_agree, parse_sp500_changes


def normalized_event(event):
    return {
        key: str(event[key])
        for key in ("effective_date", "action", "symbol", "company", "published_date", "source_url")
    }


def validate_review_payload(review, official, provider):
    event = normalized_event(review["event"])
    parsed = [
        normalized_event(asdict(e))
        for e in parse_sp500_changes(official, source_url=event["source_url"])
    ]
    if event not in parsed:
        raise ValueError("member_identity_review_official_event_differs")
    results = json.loads(provider).get("chart", {}).get("result") or []
    meta = results[0].get("meta", {}) if len(results) == 1 else {}
    if (
        review["status"] != "corroborated_for_retrospective_reconstruction"
        or meta.get("symbol") != event["symbol"]
        or meta.get("longName") != review["provider_name"]
        or not issuer_names_agree(event["company"], meta.get("longName", ""))
    ):
        raise ValueError("member_identity_review_provider_identity_differs")
    return event


def record_member_identity_review(engine, lake, universe, review, *, reviewed_at):
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("member_identity_review_requires_candidate")
    at = datetime.fromisoformat(reviewed_at) if isinstance(reviewed_at, str) else reviewed_at
    if at.utcoffset() is None:
        raise ValueError("member_identity_review_time_requires_timezone")
    with engine.begin() as c:
        sources, raw = [], []
        for kind in ("official", "provider"):
            source = (
                c.execute(
                    text(
                        "SELECT artifact_id,content_hash,fetched_at,subject_key FROM "
                        "data.source_snapshot WHERE snapshot_id=:id"
                    ),
                    dict(id=review[kind + "_snapshot_id"]),
                )
                .mappings()
                .one()
            )
            if source["content_hash"] != review[kind + "_hash"] or source["fetched_at"] > at:
                raise ValueError("member_identity_review_source_differs")
            sources.append(source)
            raw.append(lake.read(source["content_hash"]))
        event = validate_review_payload(review, *raw)
        candidates = set(
            c.scalars(
                text(
                    "SELECT security_sid FROM catalog.identifier_interval WHERE "
                    "identifier_value=:symbol AND identifier_type IN "
                    "('provider_symbol','acquisition_symbol_current','acquisition_symbol_hint')"
                ),
                dict(symbol=event["symbol"]),
            )
        )
        if candidates != {UUID(review["security_sid"])}:
            raise ValueError("member_identity_review_catalog_ambiguous")
        document = dict(
            policy="exact_official_event_identity_review_v1",
            universe=str(universe),
            event=event,
            review=review,
            reviewed_at=at.isoformat(),
            retrospective=True,
            tradability_proven=False,
        )
        fingerprint = sha256_hexdigest(document)
        aid = uuid5(NAMESPACE_URL, "member-identity-review:" + fingerprint)
        key = sha256_hexdigest(dict(universe=str(universe), event=event))
        c.execute(
            text(
                "INSERT INTO "
                "lineage.artifact(artifact_id,artifact_type,artifact_key,semantic_fingerprint,content_hash,metadata_document,published_at)"
                " VALUES(:id,'member_event_identity_review',:key,:fp,:fp,CAST(:doc AS"
                " jsonb),:at) ON CONFLICT DO NOTHING"
            ),
            dict(
                id=aid,
                key="member-event-identity:" + key,
                fp=fingerprint,
                doc=json.dumps(document),
                at=at,
            ),
        )
        for ordinal, source in enumerate(sources):
            c.execute(
                text(
                    "INSERT INTO "
                    "lineage.artifact_dependency(artifact_dependency_id,artifact_id,depends_on_artifact_id,role,ordinal)"
                    " VALUES(:id,:artifact,:source,'reviewed_identity_source',:ordinal) "
                    "ON CONFLICT DO NOTHING"
                ),
                dict(
                    id=uuid5(aid, str(source["artifact_id"])),
                    artifact=aid,
                    source=source["artifact_id"],
                    ordinal=ordinal,
                ),
            )
    return aid


def reviewed_event_identity(connection, universe, event):
    event = normalized_event(event)
    key = sha256_hexdigest(dict(universe=str(universe), event=event))
    rows = (
        connection.execute(
            text(
                "SELECT artifact_id,semantic_fingerprint,metadata_document FROM "
                "lineage.artifact WHERE artifact_type='member_event_identity_review' "
                "AND artifact_key=:key"
            ),
            dict(key="member-event-identity:" + key),
        )
        .mappings()
        .all()
    )
    if not rows:
        return None
    identities = set()
    for row in rows:
        doc = row["metadata_document"]
        if (
            sha256_hexdigest(doc) != row["semantic_fingerprint"]
            or doc["event"] != event
            or doc["universe"] != str(universe)
        ):
            raise ValueError("member_identity_review_hash_differs")
        identities.add(UUID(doc["review"]["security_sid"]))
    if len(identities) != 1:
        raise ValueError("member_identity_reviews_conflict")
    return next(iter(identities)), tuple(row["artifact_id"] for row in rows)


def capture_event_identity_review(engine, universe, event, article, identity):
    """Corroborate one unambiguous existing identity with raw issuer evidence.

    This is an exact-event retrospective link, never a general historical ticker
    interval, a new asset identity, or permission to trade that asset.
    """
    from datetime import UTC
    from urllib.parse import quote

    from curl_cffi import requests

    from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
    from style_rotation.data.ingestion.providers import capture_http
    from style_rotation.data.ingestion.repository import IngestionRepository

    if identity.security_sid is None:
        raise ValueError("membership_event_identity_requires_review:" + event["symbol"])
    lake = DockerVolumeBlobStore()
    with requests.Session(impersonate="chrome") as client:
        snapshot_id, raw, status = capture_http(
            IngestionRepository(engine, lake),
            client=client,
            url="https://query1.finance.yahoo.com/v8/finance/chart/"
            + quote(event["symbol"], safe="")
            + "?range=1d&interval=1d",
            series_key="member_event_issuer_identity_v1",
            subject_key=identity.security_sid,
        )
    if status != 200:
        raise ValueError("member_event_issuer_source_unavailable")
    results = json.loads(raw.payload).get("chart", {}).get("result") or []
    metadata = results[0].get("meta", {}) if len(results) == 1 else {}
    if metadata.get("symbol") != event["symbol"] or not issuer_names_agree(
        event["company"], metadata.get("longName", "")
    ):
        raise ValueError("membership_event_issuer_conflict:" + event["symbol"])
    import hashlib

    review = dict(
        symbol=event["symbol"],
        security_sid=identity.security_sid,
        event=normalized_event(event),
        official_snapshot_id=article["snapshot_id"],
        official_hash=article["content_hash"],
        provider_snapshot_id=str(snapshot_id),
        provider_hash=hashlib.sha256(raw.payload).hexdigest(),
        provider_name=metadata["longName"],
        provider_symbol=metadata["symbol"],
        provider_observed_at=raw.fetched_at.isoformat(),
        status="corroborated_for_retrospective_reconstruction",
        historical_first_seen_proven=False,
        tradability_proven=False,
    )
    aid = record_member_identity_review(
        engine, lake, universe, review, reviewed_at=datetime.now(UTC)
    )
    return UUID(identity.security_sid), (aid,)
