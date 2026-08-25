from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.v023.etf_manifest import load_exact20_etf_manifest
from style_rotation.v023.etf_raw_acquisition import verify_exact20_raw_batch


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline verification for exact-20 Raw batch")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("v0.23/manifests/us_etf_exact20_v1.json"),
    )
    parser.add_argument(
        "--artifact",
        type=Path,
        default=Path("v0.23/artifacts/etf_exact20_raw_wp1"),
    )
    parser.add_argument("--version", type=int, default=1)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = verify_exact20_raw_batch(
        args.artifact,
        load_exact20_etf_manifest(args.manifest),
        version=args.version,
    )
    rendered = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.output is not None:
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
