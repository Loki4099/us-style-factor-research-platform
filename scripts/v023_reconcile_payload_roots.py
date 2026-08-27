from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.persistence.session import create_postgres_engine
from style_rotation.runtime.payload_store_reconciliation import (
    published_payload_objects,
    reconcile_payload_stores,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Audit and restore published v0.22 Payload Objects across local roots."
    )
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--target-root", type=Path, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    engine = create_postgres_engine(args.database_url)
    try:
        report = reconcile_payload_stores(
            published_payload_objects(engine),
            source_root=args.source_root,
            target_root=args.target_root,
            apply=args.apply,
        )
    finally:
        engine.dispose()
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return 0 if report.healthy else 2


if __name__ == "__main__":
    raise SystemExit(main())
