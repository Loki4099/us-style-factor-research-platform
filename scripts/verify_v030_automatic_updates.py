"""Exercise the continuous dispatcher, not dated repair scripts or manual publish calls."""

import argparse
import asyncio
import json
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.runtime.application import compose_candidate
from style_rotation.runtime.continuous import expected_session
from style_rotation.runtime.pipeline_worker import PipelineWorker, latest_due


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--product", required=True)
    parser.add_argument("--timeout", type=int, default=1200)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    app = compose_candidate(acquire_runtime_lease=False, auto_update=False)

    async def verify():
        async with app.router.lifespan_context(app):
            worker = PipelineWorker(app, cfg["database_url"])
            future = asyncio.create_task(asyncio.to_thread(worker.run, products=[args.product]))
            started = time.monotonic()
            observations = []
            passed = False
            try:
                while time.monotonic() - started < args.timeout:
                    if future.done():
                        await future
                        raise RuntimeError("continuous_worker_exited_before_acceptance")
                    await asyncio.sleep(10)
                    pools = AssetPoolService(worker.engine)
                    lanes = []
                    for key, lane in PRODUCTION_LANES.items():
                        production = pools.resolve(
                            profile="production_current", activation_channel=lane.activation_channel
                        )
                        research = pools.resolve(
                            profile="research_backtest",
                            activation_channel=lane.research_source_channel,
                        )
                        expected = expected_session(lane.market_key)
                        lanes.append(
                            dict(
                                lane=key,
                                expected=str(expected),
                                production=str(production.coverage_end),
                                research=str(research.coverage_end),
                                current=min(production.coverage_end, research.coverage_end)
                                >= expected,
                            )
                        )
                    binding = app.state.product_recommendations._binding(args.product)
                    with worker.engine.connect() as c:
                        heads = [
                            tuple(str(value) for value in row)
                            for row in c.execute(
                                text(
                                    "SELECT usage_profile,activation_channel,"
                                    "asset_pool_revision_id "
                                    "FROM data.asset_pool_head ORDER BY 1,2"
                                )
                            )
                        ]
                        fingerprint = sha256_hexdigest(
                            dict(
                                heads=sha256_hexdigest(heads),
                                version=binding.product_version_id,
                                evidence_schema=4,
                            )
                        )
                        backtest = (
                            c.execute(
                                text(
                                    "SELECT coverage_start,coverage_end,content_hash "
                                    "FROM product.rolling_backtest b "
                                    "JOIN ops.pipeline_task t USING(task_key) "
                                    "WHERE product_key=:key AND product_version_id=:version "
                                    "AND b.input_fingerprint=:fingerprint AND t.state='completed' "
                                    "ORDER BY b.created_at DESC LIMIT 1"
                                ),
                                dict(
                                    key=args.product,
                                    version=binding.product_version_id,
                                    fingerprint=fingerprint,
                                ),
                            )
                            .mappings()
                            .first()
                        )
                    observation = dict(
                        at=datetime.now(UTC).isoformat(),
                        lanes=lanes,
                        backtest=dict(backtest) if backtest else None,
                    )
                    if (
                        not observations
                        or observation["lanes"] != observations[-1]["lanes"]
                        or observation["backtest"] != observations[-1]["backtest"]
                    ):
                        observations.append(observation)
                        print(json.dumps(observation, default=str), flush=True)
                    product = next(
                        p
                        for p in app.state.product_management.list()
                        if p.product_key == args.product
                    )
                    lane = next(
                        candidate
                        for candidate in PRODUCTION_LANES.values()
                        if candidate.activation_channel == product.production_activation_channel
                    )
                    from style_rotation.experiment.framework_session import FrameworkDraft

                    selection = FrameworkDraft(
                        selection=binding.configuration["framework_selection"]
                    )
                    due = latest_due(
                        lane.market_key,
                        [branch.frequencies[0] for branch in selection.selection.branches],
                        expected_session(lane.market_key),
                    )
                    if (
                        all(item["current"] for item in lanes)
                        and product.recommendation_decision_session
                        and product.recommendation_decision_session >= due
                        and backtest
                        and backtest["coverage_end"] >= expected_session(lane.market_key)
                    ):
                        passed = True
                        break
            finally:
                worker.stop.set()
                await future
                report = dict(
                    passed=passed,
                    product=args.product,
                    observations=observations,
                    manual_data_publication=False,
                    dispatcher="continuous",
                    checked_at=datetime.now(UTC).isoformat(),
                )
                (root / "reports/v0.30/p1/automatic-update-acceptance.json").write_text(
                    json.dumps(report, default=str, indent=2), encoding="utf-8"
                )
            if not passed:
                raise RuntimeError("automatic_update_acceptance_not_current")

    asyncio.run(verify())


if __name__ == "__main__":
    main()
