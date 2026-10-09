"""Read-only metadata inventory, not a full row-level acceptance test."""

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text


def main():
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_required")
    queries = {
        "assets_by_family": "SELECT instrument_family,count(*) AS count FROM catalog.security "
        "GROUP BY 1 ORDER BY 1",
        "listings_by_market": "SELECT market_key,count(*) listings,count(DISTINCT "
        "security_sid) assets FROM catalog.listing GROUP BY 1 ORDER BY "
        "1",
        "dimensions": "SELECT dimension_key,count(*) heads FROM data.asset_dimension_head "
        "GROUP BY 1 ORDER BY 1",
        "head_revision_envelopes": "SELECT "
        "r.dataset_key,r.coverage_start,r.coverage_end,count(*) "
        "heads\n"
        "            FROM data.asset_dimension_head h JOIN "
        "data.dataset_revision r USING(dataset_revision_id)\n"
        "            GROUP BY 1,2,3 ORDER BY 1,2,3",
        "datasets": "SELECT dataset_key,count(*) revisions,min(coverage_start) "
        "earliest_envelope,\n"
        "            max(coverage_end) latest_envelope FROM data.dataset_revision "
        "GROUP BY 1 ORDER BY 1",
        "raw_index": "SELECT count(*) objects,coalesce(sum(byte_count),0) indexed_bytes FROM "
        "data.raw_blob",
        "source_index": "SELECT coalesce(response_metadata->>'provider_key','unspecified') "
        "provider,\n"
        "            count(*) snapshots,max(fetched_at) last_fetch FROM "
        "data.source_snapshot GROUP BY 1 ORDER BY 1",
        "imports": "SELECT source_system_key,count(*) imports FROM "
        "data.qualified_import_snapshot GROUP BY 1 ORDER BY 1",
        "recent_tasks": "SELECT kind,subject,state,attempts,failure_code,updated_at FROM\n"
        "            (SELECT DISTINCT ON(kind,subject) * FROM "
        "ops.pipeline_task\n"
        "            ORDER BY kind,subject,updated_at DESC) x ORDER BY "
        "kind,subject",
        "workers": "SELECT worker_key,heartbeat_at,current_task FROM ops.pipeline_worker",
        "input_kinds": "SELECT input_kind,count(*) links FROM data.dataset_revision_input "
        "GROUP BY 1 ORDER BY 1",
    }
    counts = [
        "catalog.security",
        "catalog.listing",
        "catalog.asset_information",
        "catalog.security_identity_resolution",
        "catalog.security_lifecycle_event",
        "data.asset_status_head",
        "data.asset_status_revision",
        "data.universe_membership_head",
        "data.market_observation_revision",
        "data.corporate_action_revision",
        "data.factor_series_head",
        "data.source_snapshot_blob",
    ]
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
            c.execute(text("SET TRANSACTION READ ONLY"))
            report = {
                key: [dict(r) for r in c.execute(text(query)).mappings()]
                for key, query in queries.items()
            }
            report["table_counts"] = {
                table: c.scalar(text(f"SELECT count(*) FROM {table}")) for table in counts
            }
        report.update(
            checked_at=datetime.now(UTC),
            database=engine.url.database,
            metadata_only=True,
            per_asset_price_continuity_checked=False,
            raw_bytes_fully_verified=False,
            full_acceptance_started=False,
        )
        Path("reports/v0.30/p1/data-inventory-20261001.json").write_text(
            json.dumps(report, default=str, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps(report, default=str, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
