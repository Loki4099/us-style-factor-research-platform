from __future__ import annotations

import json
from pathlib import Path

from style_rotation.catalog.publication import (
    CatalogPublicationContext,
    publish_catalog_release,
)
from style_rotation.config.current_release import (
    current_release_manifest,
    validate_current_release_repository,
)
from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine


def main() -> int:
    project_root = Path(__file__).resolve().parents[1]
    release = current_release_manifest()
    validate_current_release_repository(project_root)
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    try:
        publication = publish_catalog_release(
            engine,
            project_root / release.runtime_catalog.manifest_path,
            context=CatalogPublicationContext(
                actor_key=settings.catalog_publisher_actor,
                reviewer_actor=settings.catalog_publisher_actor,
                trusted_local_authorization_bootstrap=(
                    settings.environment in {"local", "test"}
                ),
            ),
        )
    finally:
        engine.dispose()
    print(
        json.dumps(
            {
                "release_key": release.release_key,
                "catalog_version": release.runtime_catalog.catalog_version,
                "release_artifact_id": str(publication.release_artifact_id),
                "source_manifest_hash": publication.source_manifest_hash,
                "reused": publication.release_reused,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
