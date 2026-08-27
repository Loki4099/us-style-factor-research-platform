from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.factor.feature_packs import (
    MAXIMUM_V023_MODEL_FEATURES,
    build_feature_packs,
)

DEFAULT_OUTPUT = Path("v0.23/catalogs/feature_packs.v0.23.0.json")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build v0.23 ordered Feature Pack catalog")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    packs = build_feature_packs()
    document = {
        "schema_version": "v0.23.feature_pack_catalog.v1",
        "catalog_version": "0.23.0",
        "maximum_model_inputs": MAXIMUM_V023_MODEL_FEATURES,
        "pack_count": len(packs),
        "packs": [item.model_dump(mode="json") for item in packs],
    }
    payload = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.check:
        if not args.output.exists() or args.output.read_text(encoding="utf-8") != payload:
            raise SystemExit(f"generated feature pack catalog is stale: {args.output}")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
    print(json.dumps({"pack_count": len(packs), "status": "passed"}, sort_keys=True))


if __name__ == "__main__":
    main()
