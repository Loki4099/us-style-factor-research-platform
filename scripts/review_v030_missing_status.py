"""Read-only repeatable inventory; does not manufacture or publish status evidence."""

import json
from pathlib import Path

from sqlalchemy import create_engine

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.status_review import review_member_status
from style_rotation.data.unified import UnifiedAssetData


def main():
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        assets = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
        pool = AssetPoolService(engine).resolve(
            profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
        )
        review = review_member_status(engine, assets, pool)
        Path("reports/v0.30/p1/missing-status-evidence-20261001.json").write_text(
            json.dumps(review, default=str, indent=2) + "\n", encoding="utf-8"
        )
        print(json.dumps(review["summary"]))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
