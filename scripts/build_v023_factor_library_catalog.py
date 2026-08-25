from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.v023.factor_library_catalog import (
    build_factor_library_manifest,
    lint_factor_library_manifest,
)

DEFAULT_OUTPUT = Path("v0.23/catalogs/factor_library_manifest.v0.23.0.json")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the frozen v0.23 factor library manifest")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    manifest = build_factor_library_manifest()
    lint = lint_factor_library_manifest(manifest)
    payload = json.dumps(
        manifest.model_dump(mode="json"),
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    ) + "\n"
    if args.check:
        if not args.output.exists() or args.output.read_text(encoding="utf-8") != payload:
            raise SystemExit(f"generated catalog is stale: {args.output}")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")
    print(json.dumps(lint, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
