"""Bootstrap asset-owned statuses from accepted releases; no market acquisition."""

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.asset_status import adopt_status_pool
from style_rotation.data.production import PRODUCTION_LANES


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_required")
    try:
        pools = AssetPoolService(engine)
        report = dict(
            checked_at=datetime.now(UTC).isoformat(),
            sources=[],
            compiler_default_migrated=False,
            full_system_acceptance=False,
        )
        for key in (
            "us_stock_sp500",
            "us_etf_exact20",
            "cn_etf_style9_plus_star1",
            "cn_etf_industry6",
        ):
            lane = PRODUCTION_LANES[key]
            # Preserve prior quarantine evidence before considering fresh quotes.
            for profile, channel in (
                ("research_backtest", lane.research_source_channel),
                ("production_current", lane.activation_channel),
            ):
                pool = pools.resolve(profile=profile, activation_channel=channel)
                result = adopt_status_pool(engine, pool)
                item = dict(
                    channel=channel,
                    profile=profile,
                    source_revision_id=str(pool.asset_pool_revision_id),
                    **result,
                )
                report["sources"].append(item)
                print(json.dumps(item), flush=True)
        with engine.connect() as c:
            report["status_heads"] = c.scalar(text("SELECT count(*) FROM data.asset_status_head"))
            report["status_revisions"] = c.scalar(
                text("SELECT count(*) FROM data.asset_status_revision")
            )
        (root / "reports/v0.30/p1/asset-status-adoption-20260930.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
