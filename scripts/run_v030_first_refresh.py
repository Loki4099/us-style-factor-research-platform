"""Run one isolated lane for diagnostics; ongoing operation uses run_v030_pipeline.py."""

import argparse
import json
from datetime import date
from pathlib import Path

from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.runtime.continuous import refresh_lane


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lane", choices=tuple(PRODUCTION_LANES), required=True)
    parser.add_argument("--target", type=date.fromisoformat)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    return refresh_lane(
        cfg["database_url"], Path(cfg["output_root"]), args.lane, target=args.target
    )


if __name__ == "__main__":
    raise SystemExit(main())
