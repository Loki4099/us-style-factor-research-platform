"""Bootstrap asset-owned pointers from existing verified historical revisions."""

import json
from pathlib import Path

from sqlalchemy import create_engine, text

from style_rotation.data.asset_adoption import adopt_market_revision


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_only")
    with engine.connect() as c:
        revisions = list(
            c.execute(
                text(
                    "SELECT DISTINCT b.dataset_revision_id FROM data.asset_pool_hea"
                    "d h JOIN data.asset_pool_release r USING(asset_pool_revision_i"
                    "d) JOIN data.asset_pool_data_binding b USING(data_binding_set_"
                    "id) WHERE h.usage_profile='research_backtest' AND b.dataset_ro"
                    "le='valuation_market' ORDER BY b.dataset_revision_id"
                )
            ).scalars()
        )
    results = [
        adopt_market_revision(engine, Path(cfg["output_root"]) / "asset-data", revision)
        for revision in revisions
    ]
    with engine.connect() as c:
        count = c.scalar(text("SELECT count(*) FROM data.asset_dimension_head"))
    report = dict(
        results=results,
        asset_dimension_heads=count,
        physical_files_copied=0,
        consumer_migration_complete=False,
    )
    (root / "reports/v0.30/p1/asset-head-adoption-20260930.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps(report))
    engine.dispose()


if __name__ == "__main__":
    main()
