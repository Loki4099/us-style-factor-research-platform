"""Publish user-facing Asset descriptions for every v0.24 Security."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from style_rotation.catalog.asset_information import (
    AssetInformationCatalog,
    AssetInformationService,
)
from style_rotation.config.settings import get_settings
from style_rotation.persistence.database import upgrade_database
from style_rotation.persistence.session import create_postgres_engine


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default=get_settings().database_url)
    parser.add_argument(
        "--catalog",
        type=Path,
        default=Path("evidence/v0.24/asset_information.v0.24.0.json"),
    )
    arguments = parser.parse_args()
    upgrade_database(arguments.database_url)
    catalog = AssetInformationCatalog.from_path(arguments.catalog.resolve())
    engine = create_postgres_engine(arguments.database_url)
    try:
        publication = AssetInformationService(engine).publish_complete_catalog(catalog)
    finally:
        engine.dispose()
    print(
        json.dumps(
            {
                "status": "published",
                "information_version": catalog.information_version,
                "security_count": publication.security_count,
                "curated_count": publication.curated_count,
                "identity_only_count": publication.identity_only_count,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
