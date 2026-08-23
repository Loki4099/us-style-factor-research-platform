from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v023.etf_environment import FrozenEtfEnvironmentService


def main() -> int:
    parser = argparse.ArgumentParser(description="Publish the frozen v0.23 5-ETF environment")
    parser.add_argument("--created-by", required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    engine = create_postgres_engine(get_settings().database_url)
    try:
        publication = FrozenEtfEnvironmentService(engine, project_root=root).publish(
            created_by=args.created_by
        )
    finally:
        engine.dispose()
    print(json.dumps(publication.to_dict(), default=str, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
