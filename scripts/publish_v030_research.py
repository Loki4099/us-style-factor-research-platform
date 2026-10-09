"""Publish an isolated research tail from accepted production facts."""

import argparse
import json
from pathlib import Path

from sqlalchemy import create_engine

from style_rotation.data.ingestion.research import publish_research_tail
from style_rotation.data.production import PRODUCTION_LANES


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lane", choices=tuple(PRODUCTION_LANES), required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        print(
            json.dumps(
                publish_research_tail(engine, Path(cfg["output_root"]), args.lane), default=str
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
