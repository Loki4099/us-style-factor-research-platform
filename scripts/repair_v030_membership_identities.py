"""Immutable, evidence-pinned SP500 correction in the v0.30 candidate only."""

import json
import uuid
from datetime import date, datetime
from pathlib import Path

from bs4 import BeautifulSoup
from sqlalchemy import create_engine, insert, select, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.member_repair import restore_derived_exits
from style_rotation.data.unified import compare_membership
from style_rotation.persistence.v024_schema import V024_METADATA
from style_rotation.persistence.v030_migration import upgrade_candidate

BASE = uuid.UUID("5ee692f2-cc0a-59e9-9b11-5a0052f8a712")
RIGHT = uuid.UUID("8ef394a1-0068-5085-8b8a-236b26d2512d")
EQR = "e9d6af5d-8c33-5697-9d9c-57ed828c87ac"
VMRK = "a0adc90b-7d63-5012-96e1-8e7c1d7ac528"
SYMBOLS = {"HUBB", "FISV", "AMCR", "CHD", "CNC", "CCI", "PFG"}


def main():
    root = Path(__file__).resolve().parents[1]
    reports = root / "reports/v0.30/p1"
    audit = json.loads((reports / "membership-root-cause-20260930.json").read_bytes())
    receipts = json.loads((reports / "membership-repair-evidence-20260930.json").read_bytes())
    scan = json.loads((reports / "membership-full-scan-20260930.json").read_bytes())
    events = audit["suspect_events"]
    assert len(events) == 7 and {e["source_symbol"].upper() for e in events} == SYMBOLS
    assert all(
        e["source_row_sha256"] == "6b65c871548de37b6bf142b7b9f935c45f62dea0a10306e6e6195c431bb5f213"
        and e["reason_code"] == "replayed_historical_snapshot"
        and e["effective_session"].startswith("2026-08-27")
        for e in events
    )
    assert scan["reviewed_archive_window_complete"] and scan["all_archive_articles_scanned"]
    assert scan["scope_start"] <= "2026-08-27" and scan["scope_end"] >= "2026-09-28"
    assert not any(
        e["symbol"].upper() in SYMBOLS and "2026-08-27" <= e["effective_date"] <= "2026-09-28"
        for a in scan["articles"]
        for e in a.get("events", [])
    )
    holdings = next(r for r in receipts if r["key"] == "spy_holdings")
    issuer = next(r for r in receipts if r["key"] == "issuer_8k")
    assert holdings["as_of"] == "2026-09-28"
    assert {r["Ticker"] for r in holdings["relevant_rows"]} >= SYMBOLS
    lake = DockerVolumeBlobStore()
    body = " ".join(
        BeautifulSoup(lake.read(issuer["content_hash"]), "html.parser").stripped_strings
    )
    assert "formerly known as Equity Residential" in body
    assert "August 18, 2026" in body and "VMRK" in body
    assert "they continue to be valid and need not be exchanged" in body
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    upgrade_candidate(cfg["database_url"])
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    t = V024_METADATA.tables
    mr, mi = t["data.membership_revision"], t["data.universe_membership_interval"]
    observed = max(datetime.fromisoformat(r["observed_at"]) for r in receipts)
    link = dict(
        alias_security_sid=VMRK,
        canonical_security_sid=EQR,
        effective_from=date(2026, 8, 18),
        effective_to=None,
        known_at=datetime.fromisoformat(issuer["observed_at"]),
    )
    evidence = dict(
        root_cause_hash=sha256_hexdigest(audit),
        scan_hash=sha256_hexdigest(scan),
        receipts=receipts,
        alias_evidence=issuer,
        reasoning=(
            "Derived acquisition-filter exits reversed; no corresponding index"
            " events in reviewed window; current holdings corroborate. EQR sha"
            "res continue under VMRK."
        ),
        full_history_certified=False,
        provider_pit_claimed=False,
        comparison_scope=(
            "SPY holdings proxy as of 2026-09-28; not an official index constituent file"
        ),
    )
    fingerprint = sha256_hexdigest(dict(base=str(BASE), correction=evidence))
    rid = uuid.uuid5(uuid.NAMESPACE_URL, "membership-identity-repair:" + fingerprint)
    aid = uuid.uuid5(uuid.NAMESPACE_URL, "membership-identity-repair-artifact:" + fingerprint)
    check_id = uuid.uuid5(uuid.NAMESPACE_URL, "membership-identity-repair-check:" + fingerprint)
    with engine.begin() as c:
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            dict(key="reviewed-sp500-identity-repair"),
        )
        base = c.execute(select(mr).where(mr.c.membership_revision_id == BASE)).mappings().one()
        original = [
            dict(r)
            for r in c.execute(select(mi).where(mi.c.membership_revision_id == BASE)).mappings()
        ]
        parents = {base["artifact_id"]}
        expected = {r["snapshot_id"]: r["content_hash"] for r in receipts}
        expected.update({a["snapshot_id"]: a["content_hash"] for a in scan["articles"]})
        for snapshot, digest in expected.items():
            source = (
                c.execute(
                    text(
                        "SELECT artifact_id,content_hash FROM data.source_snapshot WHERE s"
                        "napshot_id=:id"
                    ),
                    dict(id=snapshot),
                )
                .mappings()
                .one()
            )
            assert source["content_hash"] == digest
            lake.read(digest)
            parents.add(source["artifact_id"])
        rows = restore_derived_exits(
            original, events, observed_at=observed, evidence_hash=fingerprint
        )
        # Historical semantics before the erroneous date must remain unchanged.
        assert not compare_membership(original, rows, base["coverage_start"], date(2026, 8, 26))
        right = list(c.execute(select(mi).where(mi.c.membership_revision_id == RIGHT)).mappings())
        differences = compare_membership(
            rows,
            right,
            date(2026, 9, 28),
            date(2026, 9, 28),
            identity_links=[link],
            known_at=observed,
        )
        assert not differences, differences
        assert sum(r["effective_to"] is None for r in rows) == 503
        existing_link = (
            c.execute(
                text(
                    "SELECT * FROM catalog.security_identity_resolution WHERE alias_se"
                    "curity_sid=:sid"
                ),
                dict(sid=VMRK),
            )
            .mappings()
            .all()
        )
        if existing_link:
            assert len(existing_link) == 1
            assert str(existing_link[0]["canonical_security_sid"]) == EQR
            assert existing_link[0]["source_snapshot_id"] == uuid.UUID(issuer["snapshot_id"])
        else:
            c.execute(
                text(
                    "INSERT INTO catalog.security_identity_resolution (alias_security_"
                    "sid,canonical_security_sid,effective_from,effective_to,known_at,s"
                    "ource_snapshot_id,evidence_document) VALUES(:alias_security_sid,:"
                    "canonical_security_sid,:effective_from,:effective_to,:known_at,:s"
                    "ource,CAST(:evidence AS jsonb))"
                ),
                dict(**link, source=issuer["snapshot_id"], evidence=json.dumps(issuer)),
            )
        reused = (
            c.scalar(select(mr.c.membership_revision_id).where(mr.c.membership_revision_id == rid))
            is not None
        )
        if not reused:
            c.execute(
                insert(t["lineage.artifact"]).values(
                    artifact_id=aid,
                    artifact_type="membership_revision",
                    artifact_key="reviewed-identity-repair:" + fingerprint,
                    semantic_fingerprint=fingerprint,
                    content_hash=fingerprint,
                    storage_uri=None,
                    metadata_document=evidence,
                    published_at=observed,
                )
            )
            for ordinal, parent in enumerate(sorted(parents, key=str)):
                c.execute(
                    insert(t["lineage.artifact_dependency"]).values(
                        artifact_dependency_id=uuid.uuid5(uuid.NAMESPACE_URL, f"{aid}:{parent}"),
                        artifact_id=aid,
                        depends_on_artifact_id=parent,
                        role="reviewed_membership_evidence",
                        ordinal=ordinal,
                    )
                )
            c.execute(
                insert(mr).values(
                    membership_revision_id=rid,
                    universe_definition_id=base["universe_definition_id"],
                    artifact_id=aid,
                    knowledge_cutoff_at=observed,
                    coverage_start=base["coverage_start"],
                    coverage_end=date(2026, 9, 28),
                    content_fingerprint=fingerprint,
                    disclosure_document=evidence,
                )
            )
            for r in rows:
                r["membership_revision_id"] = rid
                r.pop("created_at", None)
            c.execute(insert(mi), rows)
        c.execute(
            text(
                "INSERT INTO data.membership_reconciliation (reconciliation_id,lef"
                "t_revision_id,right_revision_id,coverage_start,coverage_end,resul"
                "t,evidence) VALUES(:id,:left,:right,:day,:day,'matched',CAST(:evi"
                "dence AS jsonb)) ON CONFLICT DO NOTHING"
            ),
            dict(
                id=check_id,
                left=rid,
                right=RIGHT,
                day=date(2026, 9, 28),
                evidence=json.dumps(
                    dict(
                        **evidence,
                        identity_links=[
                            dict(
                                link,
                                effective_from=str(link["effective_from"]),
                                known_at=str(link["known_at"]),
                            )
                        ],
                        differences=[],
                    )
                ),
            ),
        )
        head = (
            c.execute(
                text(
                    "SELECT * FROM data.universe_membership_head WHERE universe_defini"
                    "tion_id=:u FOR UPDATE"
                ),
                dict(u=base["universe_definition_id"]),
            )
            .mappings()
            .first()
        )
        if head and head["membership_revision_id"] != rid:
            raise ValueError("another_membership_head_requires_reconciliation_before_replacement")
        c.execute(
            text(
                "INSERT INTO data.universe_membership_head (universe_definition_id"
                ",membership_revision_id,reconciliation_id,generation) VALUES(:u,:"
                "r,:c,1) ON CONFLICT DO NOTHING"
            ),
            dict(u=base["universe_definition_id"], r=rid, c=check_id),
        )
        assert (
            c.scalar(
                text(
                    "SELECT count(*) FROM data.universe_membership_interval WHERE memb"
                    "ership_revision_id=:r AND effective_to='2026-08-27'"
                ),
                dict(r=BASE),
            )
            >= 7
        )
    report = dict(
        membership_revision_id=str(rid),
        restored_symbols=sorted(SYMBOLS),
        canonical_active_count=503,
        comparison_differences=[],
        through="2026-09-28",
        known_at=str(observed),
        identity_alias=dict(alias="VMRK", canonical="EQR", effective_from="2026-08-18"),
        unified_head_published=True,
        old_revisions_preserved=True,
        legacy_consumer_heads_changed=False,
        full_history_certified=False,
        reused=reused,
    )
    (reports / "membership-identity-repair-publication-20260930.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report))
    engine.dispose()


if __name__ == "__main__":
    main()
