"""Upgrade and attest the WP4.1 Dataset read baseline without rewriting data."""

from __future__ import annotations

import argparse
import json

from style_rotation.config.current_release import (
    current_contract_component_sha256,
    current_release_manifest,
)
from style_rotation.config.settings import get_settings
from style_rotation.data.baseline import V024BaselineRepository
from style_rotation.data.current_contract import load_current_data_contract
from style_rotation.persistence.database import database_status, upgrade_database
from style_rotation.persistence.session import create_postgres_engine


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default=get_settings().database_url)
    arguments = parser.parse_args()
    upgrade_database(arguments.database_url)
    engine = create_postgres_engine(arguments.database_url)
    try:
        dataset_keys = V024BaselineRepository(engine).register_dataset_definitions(
            load_current_data_contract(),
            contract_release_sha256=(
                current_release_manifest().contract_release.manifest_sha256
            ),
            data_contract_sha256=current_contract_component_sha256("data_contracts"),
        )
    finally:
        engine.dispose()
    status = database_status(arguments.database_url)
    print(
        json.dumps(
            {
                "status": "activated",
                "database": status.database_name,
                "alembic_revision": status.current_revision,
                "data_contract_sha256": current_contract_component_sha256(
                    "data_contracts"
                ),
                "attested_dataset_count": len(dataset_keys),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
