"""Run the isolated v0.30 durable pipeline; no credentials in process arguments."""

import argparse
import asyncio
import json
from pathlib import Path

from style_rotation.runtime.application import compose_candidate
from style_rotation.runtime.pipeline_worker import PipelineWorker


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--skip-acquisition", action="store_true")
    parser.add_argument("--skip-backtests", action="store_true")
    parser.add_argument("--lane", action="append")
    parser.add_argument("--product", action="append")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    app = compose_candidate(acquire_runtime_lease=False, auto_update=False)

    async def run():
        async with app.router.lifespan_context(app):
            worker = PipelineWorker(app, cfg["database_url"])
            await asyncio.to_thread(
                worker.run,
                once=args.once,
                lanes=args.lane,
                products=args.product,
                acquire=not args.skip_acquisition,
                backtests=not args.skip_backtests,
            )

    asyncio.run(run())


if __name__ == "__main__":
    main()
