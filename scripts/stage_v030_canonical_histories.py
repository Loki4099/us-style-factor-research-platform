"""Offline, resumable qualification of canonical histories; no head mutation in stage mode."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pandas as pd
from sqlalchemy import create_engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.complete_history import (
    POLICY,
    qualified_prior_sessions,
    rebuild_complete_history,
)
from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.listing_identity import validate_listing_pair
from style_rotation.data.market_correction import publish_correction
from style_rotation.data.unified import UnifiedAssetData

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/v0.30/p1/unified-migration"
INVENTORY = (
    ROOT
    / "reports/v0.30/p1/unification-audit-20261006/organized/identity-migration-candidates.json"
)


def stage_one(engine, service, lake, item):
    alias = UUID(item["old_listing"])
    canonical = UUID(item["target_candidates"][0])
    with engine.connect() as c:
        records = {
            r["listing_sid"]: dict(r)
            for r in c.execute(
                text("SELECT * FROM catalog.listing WHERE listing_sid IN (:a,:b)"),
                dict(a=alias, b=canonical),
            ).mappings()
        }
        heads = {
            str(r["listing_sid"]): dict(r)
            for r in c.execute(
                text(
                    "SELECT * FROM data.asset_dimension_head WHERE "
                    "dimension_key='market_daily_bar' AND listing_sid IN (:a,:b)"
                ),
                dict(a=alias, b=canonical),
            ).mappings()
        }
    validate_listing_pair(records[alias], records[canonical])
    if set(heads) != {str(alias), str(canonical)}:
        raise ValueError("migration_head_missing_or_already_switched")
    refs = [
        service.reference(s, "market_daily_bar", revision_id=heads[str(s)]["dataset_revision_id"])
        for s in (alias, canonical)
    ]
    frames = [service.read(r) for r in refs]
    required = pd.concat([f[["session_date"]] for f in frames], ignore_index=True).drop_duplicates()
    eligible, boundary = qualified_prior_sessions(engine, records[canonical], required)
    target = pd.to_datetime(required.session_date).max().date()
    frame, raw_input = rebuild_complete_history(
        engine,
        lake,
        records[canonical],
        required,
        target,
        minimum_fetched_at=max(r.knowledge_cutoff_at for r in refs),
    )
    with engine.connect() as c:
        source = dict(
            c.execute(
                text("SELECT * FROM data.dataset_revision WHERE dataset_revision_id=:id"),
                dict(id=refs[0].dataset_revision_id),
            )
            .mappings()
            .one()
        )
    revision = publish_correction(
        service,
        frame,
        refs[1],
        source,
        ["reviewed_import_alias", "full_source_reconstruction_preserves_all_prior_sessions"],
        policy=POLICY,
        extra_inputs=(raw_input,),
    )
    return dict(
        status="qualified",
        alias_listing_sid=str(alias),
        canonical_listing_sid=str(canonical),
        security_sid=str(records[canonical]["security_sid"]),
        expected_heads=heads,
        replacement_revision=str(revision),
        source_snapshot=str(raw_input.input_id),
        source_hash=raw_input.input_fingerprint,
        rows=len(frame),
        required_prior_sessions=len(eligible),
        excluded_prelisting_sessions=len(required) - len(eligible),
        reviewed_listing_start=str(boundary) if boundary else None,
        start=str(frame.session_date.min().date()),
        end=str(target),
        qualified_at=datetime.now(UTC).isoformat(),
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--limit", type=int)
    args = p.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "staged").mkdir(exist_ok=True)
    backup = json.loads((OUT / "backup.json").read_bytes())
    if not Path(backup["path"]).is_file() or Path(backup["path"]).stat().st_size != backup["bytes"]:
        raise ValueError("migration_backup_missing")
    cfg = json.loads((ROOT / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    service = UnifiedAssetData(
        engine, Path(cfg["output_root"]) / "asset-data", historical_assembly=True
    )
    lake = DockerVolumeBlobStore()
    items = json.loads(INVENTORY.read_bytes())
    if args.limit:
        items = items[: args.limit]
    results = []
    # Sequential bounded source requests; each completed item is a restart checkpoint.
    for i, item in enumerate(items):
        path = OUT / "staged" / (item["old_listing"] + ".json")
        if path.exists():
            result = json.loads(path.read_bytes())
            if result.get("status") == "qualified":
                with engine.connect() as c:
                    source_time = c.scalar(
                        text("SELECT fetched_at FROM data.source_snapshot WHERE snapshot_id=:id"),
                        dict(id=result["source_snapshot"]),
                    )
                    floor = c.scalar(
                        text(
                            "SELECT max(knowledge_cutoff_at) FROM "
                            "data.dataset_revision WHERE "
                            "dataset_revision_id=ANY(CAST(:ids AS uuid[]))"
                        ),
                        dict(
                            ids=[
                                h["dataset_revision_id"] for h in result["expected_heads"].values()
                            ]
                        ),
                    )
                if source_time is not None and source_time >= floor:
                    results.append(result)
                    continue
        try:
            result = stage_one(engine, service, lake, item)
        except Exception as error:
            # Never dump DB URLs/SQL parameter values into evidence.
            result = dict(
                status="blocked",
                alias_listing_sid=item["old_listing"],
                security_key=item["security_key"],
                error_type=type(error).__name__,
                reason=str(error)[:400]
                if isinstance(error, (ValueError, LookupError, KeyError))
                else type(error).__name__,
            )
        path.write_text(json.dumps(result, default=str, indent=2), encoding="utf-8")
        results.append(result)
        print(
            json.dumps(
                dict(
                    item=i + 1,
                    total=len(items),
                    security=item["security_key"],
                    status=result["status"],
                    reason=result.get("reason"),
                )
            ),
            flush=True,
        )
    report = dict(
        schema="canonical_history_staging.v1",
        inventory_hash=sha256_hexdigest(json.loads(INVENTORY.read_bytes())),
        qualified=sum(r["status"] == "qualified" for r in results),
        blocked=[r for r in results if r["status"] != "qualified"],
        head_switch_performed=False,
        total=len(results),
    )
    (OUT / "staging-summary.json").write_text(
        json.dumps(report, default=str, indent=2), encoding="utf-8"
    )
    print(json.dumps(report, default=str), flush=True)


if __name__ == "__main__":
    main()
