"""Register a reviewed retrospective member revision; never activate an asset-pool head."""

import json
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

from sqlalchemy import create_engine, insert, select, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.membership import MemberChange, correct_intervals
from style_rotation.persistence.v024_schema import V024_METADATA


def main():
    root = Path(__file__).resolve().parents[1]
    reports = root / "reports/v0.30/p1"
    scan = json.loads((reports / "membership-full-scan-20260930.json").read_bytes())
    review = json.loads((reports / "membership-identity-review-20260930.json").read_bytes())
    prior_review = json.loads(
        (reports / "membership-discovered-corrections-20260930.json").read_bytes()
    )
    tail = json.loads((reports / "research-tail-preflight-20260930.json").read_bytes())
    target = date.fromisoformat(tail["target"])
    if (
        not scan["reviewed_archive_window_complete"]
        or date.fromisoformat(scan["scope_end"]) < target
        or date.fromisoformat(scan["scope_start"]) > date.fromisoformat(tail["start"])
    ):
        raise ValueError("membership_announcement_window_not_reviewed")
    if prior_review["base_membership_revision"] != review["base_membership_revision"]:
        raise ValueError("membership_review_base_differs")
    identities = {r["symbol"]: r for r in review["reviews"]}
    if any(
        r["status"] != "corroborated_for_retrospective_reconstruction" for r in identities.values()
    ):
        raise ValueError("membership_identity_review_incomplete")
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    lake = DockerVolumeBlobStore()
    tables = V024_METADATA.tables
    revisions = tables["data.membership_revision"]
    intervals = tables["data.universe_membership_interval"]
    artifacts = tables["lineage.artifact"]
    dependencies = tables["lineage.artifact_dependency"]
    base_id = uuid.UUID(review["base_membership_revision"])
    observed = datetime.fromisoformat(review["reviewed_at"])
    old_context = {r["event"]["symbol"]: r for r in prior_review["events"]}
    snapshots = {scan["archive_snapshot_id"]}
    snapshots.update(a["snapshot_id"] for a in scan["articles"])
    snapshots.update(r["provider_snapshot_id"] for r in identities.values())
    snapshots.update(r["official_snapshot_id"] for r in identities.values())
    expected_hashes = {a["snapshot_id"]: a["content_hash"] for a in scan["articles"]}
    expected_hashes.update(
        {r["provider_snapshot_id"]: r["provider_hash"] for r in identities.values()}
    )
    expected_hashes.update(
        {r["official_snapshot_id"]: r["official_hash"] for r in identities.values()}
    )
    with engine.begin() as c:
        base = dict(
            c.execute(select(revisions).where(revisions.c.membership_revision_id == base_id))
            .mappings()
            .one()
        )
        original = [
            dict(r)
            for r in c.execute(
                select(intervals).where(intervals.c.membership_revision_id == base_id)
            ).mappings()
        ]
        parents = {base["artifact_id"]}
        for sid in snapshots:
            source = (
                c.execute(
                    text(
                        "SELECT artifact_id,content_hash,fetched_at FROM data.source_snapshot "
                        "WHERE snapshot_id=:id"
                    ),
                    dict(id=sid),
                )
                .mappings()
                .one()
            )
            if sid in expected_hashes and source["content_hash"] != expected_hashes[sid]:
                raise ValueError("membership_review_snapshot_hash_differs")
            lake.read(source["content_hash"])
            parents.add(source["artifact_id"])
            observed = max(observed, source["fetched_at"])
        groups = {}
        for row in original:
            groups.setdefault(str(row["security_sid"]), []).append(row)
        changes = {}
        for article in scan["articles"]:
            for event in article.get("events", []):
                effective = date.fromisoformat(event["effective_date"])
                if effective > target:
                    continue
                symbol = event["symbol"]
                mapped = identities.get(symbol) or old_context[symbol]
                sid = mapped.get("security_sid", mapped.get("candidate_security_sid"))
                parsed = MemberChange(
                    effective,
                    event["action"],
                    symbol,
                    event["company"],
                    date.fromisoformat(event["published_date"]),
                    event["source_url"],
                )
                old = tuple((r["effective_from"], r["effective_to"]) for r in groups.get(sid, []))
                if effective < date.fromisoformat(tail["start"]):
                    if correct_intervals(old, (parsed,)) != tuple(sorted(old)):
                        raise ValueError("membership_baseline_overlap_differs")
                else:
                    if event != identities[symbol]["event"]:
                        raise ValueError("membership_event_identity_evidence_differs")
                    changes.setdefault(sid, []).append(parsed)
        rows = []
        for sid in sorted(set(groups) | set(changes)):
            previous = groups.get(sid, [])
            old = tuple((r["effective_from"], r["effective_to"]) for r in previous)
            corrected = correct_intervals(old, tuple(changes.get(sid, ())))
            for start, end in corrected:
                unchanged = next(
                    (
                        r
                        for r in previous
                        if (r["effective_from"], r["effective_to"]) == (start, end)
                    ),
                    None,
                )
                rows.append(
                    dict(
                        security_sid=sid,
                        effective_from=start,
                        effective_to=end,
                        known_at=unchanged["known_at"] if unchanged else observed,
                        knowledge_class=unchanged["knowledge_class"]
                        if unchanged
                        else "retrospective_official_change_reviewed",
                        source_fingerprint=unchanged["source_fingerprint"]
                        if unchanged
                        else sha256_hexdigest(
                            dict(
                                identity=identities[next(e.symbol for e in changes[sid])],
                                interval=(start, end),
                            )
                        ),
                    )
                )
        disclosure = dict(
            policy="reviewed_official_archive_reconstruction_v1",
            base_membership_revision=str(base_id),
            scope_start=scan["scope_start"],
            scope_end=scan["scope_end"],
            archive_snapshot_id=scan["archive_snapshot_id"],
            provider_pit_claim=False,
            review_hash=sha256_hexdigest(review),
            scan_hash=sha256_hexdigest(scan),
            reviewed_events=sum(len(v) for v in changes.values()),
        )
        fingerprint = sha256_hexdigest(
            dict(
                base=base["content_fingerprint"],
                rows=rows,
                through=target,
                disclosure=disclosure,
                known_at=observed,
            )
        )
        revision_id = uuid.uuid5(uuid.NAMESPACE_URL, "v030-reviewed-membership:" + fingerprint)
        artifact_id = uuid.uuid5(
            uuid.NAMESPACE_URL, "v030-reviewed-membership-artifact:" + fingerprint
        )
        reused = (
            c.scalar(
                select(revisions.c.membership_revision_id).where(
                    revisions.c.membership_revision_id == revision_id
                )
            )
            is not None
        )
        if not reused:
            c.execute(
                insert(artifacts).values(
                    artifact_id=artifact_id,
                    artifact_type="membership_revision",
                    artifact_key="reviewed-sp500:" + fingerprint,
                    semantic_fingerprint=fingerprint,
                    content_hash=fingerprint,
                    storage_uri=None,
                    metadata_document=disclosure,
                    published_at=datetime.now(UTC),
                )
            )
            for ordinal, parent in enumerate(sorted(parents, key=str)):
                c.execute(
                    insert(dependencies).values(
                        artifact_dependency_id=uuid.uuid5(
                            uuid.NAMESPACE_URL, f"{artifact_id}:{parent}"
                        ),
                        artifact_id=artifact_id,
                        depends_on_artifact_id=parent,
                        role="reviewed_membership_evidence",
                        ordinal=ordinal,
                    )
                )
            c.execute(
                insert(revisions).values(
                    membership_revision_id=revision_id,
                    universe_definition_id=base["universe_definition_id"],
                    artifact_id=artifact_id,
                    knowledge_cutoff_at=observed,
                    coverage_start=base["coverage_start"],
                    coverage_end=target,
                    content_fingerprint=fingerprint,
                    disclosure_document=disclosure,
                )
            )
            c.execute(
                insert(intervals),
                [
                    dict(
                        **r,
                        membership_revision_id=revision_id,
                        universe_definition_id=base["universe_definition_id"],
                    )
                    for r in rows
                ],
            )
    report = dict(
        membership_revision_id=str(revision_id),
        content_fingerprint=fingerprint,
        intervals=len(rows),
        securities=len({r["security_sid"] for r in rows}),
        through=str(target),
        knowledge_cutoff_at=str(observed),
        reused=reused,
        asset_pool_head_activated=False,
    )
    (reports / "reviewed-membership-publication-20260930.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report))
    engine.dispose()


if __name__ == "__main__":
    main()
