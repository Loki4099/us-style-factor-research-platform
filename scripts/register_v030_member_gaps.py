"""Register audited provider failures without changing any publication head."""

import argparse
import json
import uuid
from pathlib import Path

from sqlalchemy import create_engine, text

from style_rotation.data.ingestion.gaps import research_gaps


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tail-audit", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    reports = root / "reports/v0.30/p1"
    audit_name = (
        "research-tail-preflight-20260930.json"
        if args.tail_audit
        else "member-price-gaps-20260930.json"
    )
    audit = json.loads((reports / audit_name).read_bytes())
    failures = json.loads(
        (
            reports
            / (
                "research-tail-backfill-20260930.json"
                if args.tail_audit
                else "member-price-backfill-20260930.json"
            )
        ).read_bytes()
    )
    changes = json.loads((reports / "membership-corrections-20260930.json").read_bytes())
    config = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(config["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    with engine.begin() as c:
        scope = (
            c.execute(
                text(
                    "SELECT artifact_id,universe_definition_id FROM "
                    "data.membership_revision WHERE membership_revision_id=:id"
                ),
                dict(id=changes["base_membership_revision"]),
            )
            .mappings()
            .one()
        )
        for asset in audit["assets"]:
            if not asset["missing_sessions"]:
                continue
            symbol = asset.get("symbol", asset.get("name"))
            failure = next((x for x in failures["results"] if x["symbol"] == symbol), None)
            if failure is None:
                continue
            assert failure["status"] == "provider_no_price_rows"
            snapshot = c.execute(
                text("SELECT content_hash FROM data.source_snapshot WHERE snapshot_id=:id"),
                dict(id=failure["snapshot_id"]),
            ).scalar_one()
            evidence = json.dumps(
                dict(
                    symbol=symbol,
                    snapshot_id=failure["snapshot_id"],
                    content_hash=snapshot,
                    audit=audit_name,
                    identity_status=asset.get("identity_status", "existing_research_listing"),
                )
            )
            for session in asset["missing_sessions"]:
                key = (
                    f"yahoo_chart_member_gap_v1:{scope['artifact_id']}:"
                    f"{asset['security_sid']}:{session}"
                )
                c.execute(
                    text("""INSERT INTO ops.collection_gap
                    (gap_id,source_key,scope_artifact_id,subject_key,usage_profile,session_date,
                     reason_code,status,first_observed_at,last_observed_at,resolution_evidence)
                    VALUES (:id,'yahoo_chart_member_gap_v1',:scope,:subject,'research_backtest',
                     :session,'provider_no_price_rows','blocked',now(),now(),
                     CAST(:evidence AS jsonb))
                    ON CONFLICT (source_key,scope_artifact_id,subject_key,usage_profile,
                                 session_date,reason_code)
                    DO UPDATE SET last_observed_at=now(),
                        resolution_evidence=EXCLUDED.resolution_evidence
                    WHERE ops.collection_gap.status IN ('open','retry_wait','blocked')"""),
                    dict(
                        id=uuid.uuid5(uuid.NAMESPACE_URL, key),
                        scope=scope["artifact_id"],
                        subject=asset["security_sid"],
                        session=session,
                        evidence=evidence,
                    ),
                )
        result = research_gaps(c, scope["universe_definition_id"])
    engine.dispose()
    (reports / "member-gap-registration-20260930.json").write_text(
        json.dumps(result, default=str, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, default=str))


if __name__ == "__main__":
    main()
