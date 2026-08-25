from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.v023.etf_manifest import load_exact20_etf_manifest
from style_rotation.v023.etf_raw_acquisition import PortableExact20Acquirer


def main() -> int:
    parser = argparse.ArgumentParser(description="Acquire the frozen v0.23 exact-20 Raw batch")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("v0.23/manifests/us_etf_exact20_v1.json"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("v0.23/artifacts/etf_exact20_raw_wp1"),
    )
    parser.add_argument("--limit", type=int)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--max-workers", type=int, default=1)
    parser.add_argument("--backoff-seconds", type=float, default=2.0)
    args = parser.parse_args()
    manifest = load_exact20_etf_manifest(args.manifest)
    acquirer = PortableExact20Acquirer(
        manifest,
        args.output,
        max_attempts=args.max_attempts,
        max_workers=args.max_workers,
        backoff_seconds=args.backoff_seconds,
    )
    result = acquirer.plan(limit=args.limit) if args.dry_run else acquirer.run(limit=args.limit)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if args.dry_run or result.get("complete") else 2


if __name__ == "__main__":
    raise SystemExit(main())
