"""Atomic offline activation of an entirely qualified canonical identity migration."""

import argparse
import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, text
from stage_v030_canonical_histories import INVENTORY, OUT, ROOT

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.complete_history import qualified_prior_sessions, require_complete_history
from style_rotation.data.listing_identity import validate_listing_pair
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.persistence.v030_migration import upgrade_candidate


def activate(engine, data_root, items):
    assets = UnifiedAssetData(engine, data_root, historical_assembly=True)
    with engine.connect() as lease:
        acquired = []
        try:
            for key in (250018525, 300029001):
                if not lease.scalar(text("SELECT pg_try_advisory_lock(:key)"), dict(key=key)):
                    raise ValueError("identity_migration_requires_stopped_client_and_worker")
                acquired.append(key)
            with engine.begin() as c:
                c.execute(text("LOCK TABLE data.asset_dimension_head IN SHARE ROW EXCLUSIVE MODE"))
                # Verify every precondition before touching any active identity or head.
                for item in items:
                    a, b = UUID(item["alias_listing_sid"]), UUID(item["canonical_listing_sid"])
                    records = {
                        r["listing_sid"]: dict(r)
                        for r in c.execute(
                            text("SELECT * FROM catalog.listing WHERE listing_sid IN (:a,:b)"),
                            dict(a=a, b=b),
                        ).mappings()
                    }
                    validate_listing_pair(records[a], records[b])
                    heads = {
                        str(r["listing_sid"]): dict(r)
                        for r in c.execute(
                            text(
                                "SELECT * FROM data.asset_dimension_head WHERE "
                                "listing_sid IN (:a,:b) AND "
                                "dimension_key='market_daily_bar'"
                            ),
                            dict(a=a, b=b),
                        ).mappings()
                    }
                    for sid in (str(a), str(b)):
                        expected = item["expected_heads"][sid]
                        if (
                            sid not in heads
                            or str(heads[sid]["dataset_revision_id"])
                            != expected["dataset_revision_id"]
                            or heads[sid]["generation"] != expected["generation"]
                        ):
                            raise ValueError("migration_expected_head_changed:" + sid)
                    revision = UUID(item["replacement_revision"])
                    qualified = c.scalar(
                        text(
                            "SELECT EXISTS(SELECT 1 FROM "
                            "data.dataset_quality_assessment WHERE "
                            "dataset_revision_id=:r AND admission_status='passed' AND "
                            "blocker_count=0 AND policy_key=:policy)"
                        ),
                        dict(r=revision, policy="canonical_full_source_history.v1"),
                    )
                    if not qualified:
                        raise ValueError("migration_replacement_not_qualified")
                    source_time = c.scalar(
                        text("SELECT fetched_at FROM data.source_snapshot WHERE snapshot_id=:id"),
                        dict(id=item["source_snapshot"]),
                    )
                    floor = c.scalar(
                        text(
                            "SELECT max(knowledge_cutoff_at) FROM "
                            "data.dataset_revision WHERE "
                            "dataset_revision_id=ANY(CAST(:ids AS uuid[]))"
                        ),
                        dict(
                            ids=[h["dataset_revision_id"] for h in item["expected_heads"].values()]
                        ),
                    )
                    if source_time is None or source_time < floor:
                        raise ValueError("migration_source_older_than_replaced_facts")
                    replacement = assets.read(
                        assets.reference(b, "market_daily_bar", revision_id=revision)
                    )
                    for sid in (a, b):
                        old = assets.read(
                            assets.reference(
                                sid,
                                "market_daily_bar",
                                revision_id=heads[str(sid)]["dataset_revision_id"],
                            )
                        )
                        old, boundary = qualified_prior_sessions(c, records[b], old)
                        if (
                            boundary is not None
                            and replacement.session_date.min().date() < boundary
                        ):
                            raise ValueError("migration_reintroduces_prelisting_history")
                        require_complete_history(
                            replacement,
                            old,
                            listing_sid=b,
                            security_sid=records[b]["security_sid"],
                            currency=records[b]["currency"],
                            target=datetime.fromisoformat(item["end"]).date(),
                        )
                for item in items:
                    a, b = UUID(item["alias_listing_sid"]), UUID(item["canonical_listing_sid"])
                    revision = UUID(item["replacement_revision"])
                    c.execute(
                        text(
                            "INSERT INTO "
                            "data.asset_history_link("
                            "listing_sid,dimension_key,dataset_revision_id) "
                            "VALUES(:l,'market_daily_bar',:r) ON CONFLICT DO NOTHING"
                        ),
                        dict(l=b, r=revision),
                    )
                    c.execute(
                        text(
                            "UPDATE data.asset_dimension_head SET "
                            "dataset_revision_id=:r,generation=generation+1,updated_at=now() "
                            "WHERE listing_sid=:l AND dimension_key='market_daily_bar'"
                        ),
                        dict(l=b, r=revision),
                    )
                    c.execute(
                        text(
                            "DELETE FROM data.asset_dimension_head WHERE "
                            "listing_sid=:l AND dimension_key='market_daily_bar'"
                        ),
                        dict(l=a),
                    )
                    c.execute(
                        text(
                            "INSERT INTO "
                            "catalog.listing_identity_resolution("
                            "alias_listing_sid,canonical_listing_sid,security_sid,"
                            "evidence_fingerprint,evidence_document) "
                            "VALUES(:a,:b,:s,:fp,CAST(:doc AS jsonb))"
                        ),
                        dict(
                            a=a,
                            b=b,
                            s=item["security_sid"],
                            fp=sha256_hexdigest(item),
                            doc=json.dumps(item),
                        ),
                    )
                remaining = c.scalar(
                    text(
                        "SELECT count(*) FROM data.asset_dimension_head h JOIN "
                        "catalog.listing_identity_resolution i ON "
                        "i.alias_listing_sid=h.listing_sid"
                    )
                )
                if remaining:
                    raise ValueError("retired_listing_heads_remain")
            return dict(
                applied_at=datetime.now(UTC).isoformat(),
                mapped=len(items),
                retired_alias_heads=0,
                remaining_alias_heads=remaining,
                evidence_fingerprint=sha256_hexdigest(items),
            )
        finally:
            for key in reversed(acquired):
                lease.execute(text("SELECT pg_advisory_unlock(:key)"), dict(key=key))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--apply", action="store_true")
    args = p.parse_args()
    candidates = json.loads(INVENTORY.read_bytes())
    items = []
    for candidate in candidates:
        path = OUT / "staged" / (candidate["old_listing"] + ".json")
        if not path.is_file():
            raise ValueError("migration_staging_incomplete")
        item = json.loads(path.read_bytes())
        if item.get("status") != "qualified":
            raise ValueError("migration_staging_blocked:" + candidate["security_key"])
        if (
            item["canonical_listing_sid"] != candidate["target_candidates"][0]
            or item["security_sid"] != candidate["security_sid"]
        ):
            raise ValueError("migration_staged_mapping_differs")
        items.append(item)
    if not args.apply:
        print(json.dumps(dict(qualified=len(items), apply=False)))
        return
    backup = json.loads((OUT / "backup.json").read_bytes())
    with Path(backup["path"]).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != backup["sha256"]:
            raise ValueError("migration_backup_hash_mismatch")
    cfg = json.loads((ROOT / "deployment/v030-runtime.json").read_bytes())
    upgrade_candidate(cfg["database_url"])
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    result = activate(engine, Path(cfg["output_root"]) / "asset-data", items)
    result["retired_alias_heads"] = result["mapped"]
    (OUT / "identity-activation.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
