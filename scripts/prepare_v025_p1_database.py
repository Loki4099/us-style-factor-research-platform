"""Migrate only the named isolated P1 database, never the active instance."""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import create_engine, insert, select, text, update


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-previous-candidate-sha256")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    os.environ["STYLE_ROTATION_CANDIDATE_MANIFEST"] = str(
        root / "v0.25/contract_release.v0.25.0.json"
    )
    from style_rotation.config.runtime_release import runtime_contract_release
    from style_rotation.core.canonical import sha256_hexdigest
    from style_rotation.data.baseline import V024BaselineRepository
    from style_rotation.data.contracts import DataContractsCatalog
    from style_rotation.persistence.v024_schema import V024_METADATA
    from style_rotation.product.timing import TIMING_METADATA

    engine = create_engine(
        "postgresql+psycopg://style_rotation:style_rotation@127.0.0.1:55525/style_rotation_v025_p1"
    )
    release = runtime_contract_release()
    table = V024_METADATA.tables["ops.database_baseline"]
    document = {
        "release_key": release.manifest.release_key,
        "system_version": release.manifest.contract_version,
        "alembic_revision": "v025_p1_candidate_001",
        "contract_release_sha256": release.sha256,
    }
    with engine.begin() as connection:
        if connection.scalar(text("SELECT current_database()")) != "style_rotation_v025_p1":
            raise ValueError("isolated_candidate_database_required")
        existing = (
            connection.execute(select(table).where(table.c.release_key == document["release_key"]))
            .mappings()
            .one_or_none()
        )
        if existing is not None and existing["contract_release_sha256"] != release.sha256:
            if existing["contract_release_sha256"] != args.expected_previous_candidate_sha256:
                raise ValueError("candidate_database_release_changed_requires_explicit_migration")
            connection.execute(text("ALTER TABLE ops.database_baseline DISABLE TRIGGER USER"))
            connection.execute(
                update(table)
                .where(table.c.database_baseline_id == existing["database_baseline_id"])
                .values(
                    **document,
                    database_baseline_id=uuid5(NAMESPACE_URL, f"v025-p1-baseline:{release.sha256}"),
                    baseline_fingerprint=sha256_hexdigest(document),
                    activated_at=datetime.now(UTC),
                )
            )
            connection.execute(text("ALTER TABLE ops.database_baseline ENABLE TRIGGER USER"))
        if existing is None:
            connection.execute(
                insert(table).values(
                    **document,
                    database_baseline_id=uuid5(NAMESPACE_URL, f"v025-p1-baseline:{release.sha256}"),
                    baseline_fingerprint=sha256_hexdigest(document),
                    activated_at=datetime.now(UTC),
                )
            )
        TIMING_METADATA.create_all(connection)
        connection.execute(
            text((root / "v0.25/migrations/product_framework_schedule.sql").read_text())
        )
        connection.execute(
            text((root / "v0.25/migrations/product_version_release.sql").read_text())
        )
    V024BaselineRepository(engine).register_dataset_definitions(
        DataContractsCatalog.model_validate_json(
            release.component_path("data_contracts").read_bytes()
        ),
        contract_release_sha256=release.sha256,
        data_contract_sha256=release.component_sha256("data_contracts"),
    )
    print("Candidate PostgreSQL migration and five-component attestation complete")


if __name__ == "__main__":
    main()
