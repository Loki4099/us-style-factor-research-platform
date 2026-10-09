"""Export candidate freshness and actual product evidence; never include credentials."""

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.product.management import ProductManagementService
from style_rotation.runtime.continuous import expected_session
from style_rotation.runtime.freshness import product_freshness


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    active = json.loads((root / "deployment/active-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    pools = AssetPoolService(engine)
    lanes = []
    products = []
    for key, lane in PRODUCTION_LANES.items():
        p = pools.resolve(profile="production_current", activation_channel=lane.activation_channel)
        r = pools.resolve(
            profile="research_backtest", activation_channel=lane.research_source_channel
        )
        expected = expected_session(lane.market_key)
        lanes.append(
            dict(
                lane=key,
                expected=str(expected),
                production=str(p.coverage_end),
                research=str(r.coverage_end),
                production_current=p.coverage_end >= expected,
                research_current=r.coverage_end >= expected,
            )
        )
    expected_products = {
        p["product_key"]: p for p in product_freshness(engine, Path(cfg["output_root"]))
    }
    for product in ProductManagementService(
        engine, product_root=Path(cfg["output_root"]) / "product-evidence"
    ).list():
        if product.lifecycle_state != "active":
            continue
        lane = next(
            v
            for v in PRODUCTION_LANES.values()
            if v.activation_channel == product.production_activation_channel
        )
        freshness = expected_products[product.product_key]
        due = freshness["expected_signal_session"]
        with engine.connect() as c:
            backtest = c.scalar(
                text(
                    "SELECT max(coverage_end) FROM product.rolling_backtest "
                    "WHERE product_version_id=:version"
                ),
                dict(version=product.active_product_version_id),
            )
        products.append(
            dict(
                product_key=product.product_key,
                market=lane.market_key,
                due=str(due),
                strategy_frequencies=freshness["frequencies"],
                recommendation=str(product.recommendation_decision_session)
                if product.recommendation_decision_session
                else None,
                recommendation_current=bool(
                    product.recommendation_decision_session
                    and product.recommendation_decision_session >= due
                ),
                rolling_backtest=str(backtest) if backtest else None,
            )
        )
    with engine.connect() as c:
        worker = (
            c.execute(
                text(
                    "SELECT worker_key,process_id,heartbeat_at,current_task "
                    "FROM ops.pipeline_worker"
                )
            )
            .mappings()
            .all()
        )
        counts = {
            table: c.scalar(text("SELECT count(*) FROM " + table))
            for table in [
                "data.raw_blob",
                "data.market_observation_revision",
                "data.corporate_action_revision",
                "product.rolling_backtest",
            ]
        }
    report = dict(
        checked_at=datetime.now(UTC).isoformat(),
        formal_api_switched=active.get("development_runtime") == "v0.30",
        lanes=lanes,
        products=products,
        worker=[dict(r) for r in worker],
        counts=counts,
        approval_block=(
            "formal runtime switch requires explicit approval after automatic review rejection"
        ),
        unresolved=[
            *[
                f"{lane['lane']} market data: production={lane['production']}, "
                f"research={lane['research']}, expected={lane['expected']}"
                for lane in lanes
                if not lane["production_current"] or not lane["research_current"]
            ],
            "Historical membership changes and offline gaps without daily observations "
            "still require an evidence-backed member-event release",
            "Remaining products full rolling-backtest regression "
            "against the new historical release",
            "Five completed CN and US trading days of unattended observation",
        ],
    )
    path = root / "reports/v0.30/p1/pipeline-acceptance.json"
    path.write_text(json.dumps(report, default=str, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            dict(
                production_lanes_current=sum(r["production_current"] for r in lanes),
                research_lanes_current=sum(r["research_current"] for r in lanes),
                active_products=len(products),
                recommendations_current=sum(r["recommendation_current"] for r in products),
                formal_api_switched=report["formal_api_switched"],
            ),
            default=str,
        )
    )
    engine.dispose()


if __name__ == "__main__":
    main()
