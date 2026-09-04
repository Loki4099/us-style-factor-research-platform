"""Run WP2.5 Asset Pool acceptance and publish its evidence atomically."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.config.settings import get_settings
from style_rotation.data.acceptance import accept_v024_asset_pools, write_acceptance_report
from style_rotation.persistence.session import create_postgres_engine


def main() -> int:
    arguments = _parser().parse_args()
    engine = create_postgres_engine(arguments.database_url)
    try:
        report = accept_v024_asset_pools(
            engine,
            database_url=arguments.database_url,
            project_root=arguments.project_root.resolve(),
            data_root=arguments.data_root.resolve(),
        )
        write_acceptance_report(report, arguments.output.resolve())
    finally:
        engine.dispose()
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default=get_settings().database_url)
    parser.add_argument("--project-root", type=Path, default=Path("."))
    parser.add_argument("--data-root", type=Path, default=Path("data/v024"))
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/v024/wp2.5-asset-pool-acceptance.json"),
    )
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
