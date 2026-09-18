from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.factor.library_catalog import (
    FACTOR_REGISTRY_PATH,
    lint_factor_registry,
)
from style_rotation.factor.library_contracts import FactorRegistry


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Validate and canonically format the unique v0.24 Factor Registry"
    )
    parser.add_argument("--registry", type=Path, default=FACTOR_REGISTRY_PATH)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()

    registry = FactorRegistry.model_validate(
        json.loads(args.registry.read_text(encoding="utf-8"))
    )
    document = registry.model_dump(mode="json")
    # The historical v0.24 document predates this optional v0.25 field.
    # Preserve its original canonical bytes; active v0.25 bindings remain serialized.
    if document.get("framework_inputs") is None:
        document.pop("framework_inputs", None)
    payload = (
        json.dumps(
            document,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    if args.check:
        if args.registry.read_text(encoding="utf-8") != payload:
            raise SystemExit(f"Factor Registry is not canonical: {args.registry}")
    else:
        args.registry.write_text(payload, encoding="utf-8")
    print(json.dumps(lint_factor_registry(registry), ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
