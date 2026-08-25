from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import create_engine

from style_rotation.v023.etf_exact20_environment import Exact20EtfEnvironmentService


def main() -> int:
    parser = argparse.ArgumentParser(description="Publish frozen exact20 ETF WP4 staging closure")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument("--created-by", default="codex-etf-exact20-wp4")
    args = parser.parse_args()
    engine = create_engine(args.database_url)
    publication = Exact20EtfEnvironmentService(engine, project_root=args.project_root).publish(
        created_by=args.created_by
    )
    print(json.dumps(publication.to_dict(), default=str, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
