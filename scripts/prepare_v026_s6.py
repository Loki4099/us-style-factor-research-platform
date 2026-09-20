"""Verify the restored S6 database before adding candidate attestations.

Never writes the active database. The backup is created/restored with pg_dump/pg_restore.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import create_engine, insert, select, text, update

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/v0.26"
DATABASE_NAME = "style_rotation_v026_s6"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--expected-previous-candidate-sha256")
    args = parser.parse_args()
    from verify_v025_restore import snapshot

    active = json.loads((ROOT / "deployment/active-runtime.json").read_bytes())
    url = active["database_url"].rsplit("/", 1)[0] + "/" + DATABASE_NAME
    receipt_path = OUT / "s6-restored-database.json"
    if not receipt_path.exists():
        original, restored = snapshot(active["database_url"]), snapshot(url)
        if original != restored:
            raise ValueError("restored_database_does_not_match_active_snapshot")
        with (OUT / "s6-recovery/database.dump").open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        receipt_path.write_text(
            json.dumps(
                {
                    "status": "verified",
                    "database": DATABASE_NAME,
                    "backup_sha256": digest,
                    "tables": restored,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
    os.environ["STYLE_ROTATION_CANDIDATE_MANIFEST"] = str(
        ROOT / "v0.26/contracts/contract_release.v0.26.0.json"
    )
    from style_rotation.config.runtime_release import runtime_contract_release
    from style_rotation.core.canonical import sha256_hexdigest
    from style_rotation.data.baseline import V024BaselineRepository
    from style_rotation.data.contracts import DataContractsCatalog
    from style_rotation.persistence.v024_schema import V024_METADATA
    from style_rotation.product.management import ProductManagementService

    release = runtime_contract_release()
    engine = create_engine(url)
    table = V024_METADATA.tables["ops.database_baseline"]
    identity = dict(
        release_key=release.manifest.release_key,
        system_version=release.manifest.contract_version,
        alembic_revision="v026_s6_candidate_001",
        contract_release_sha256=release.sha256,
    )
    with engine.begin() as connection:
        assert connection.scalar(text("SELECT current_database()")) == DATABASE_NAME
        row = (
            connection.execute(select(table).where(table.c.release_key == identity["release_key"]))
            .mappings()
            .one_or_none()
        )
        if row is None:
            connection.execute(
                insert(table).values(
                    **identity,
                    database_baseline_id=uuid5(NAMESPACE_URL, "v026-s6:" + release.sha256),
                    baseline_fingerprint=sha256_hexdigest(identity),
                    activated_at=datetime.now(UTC),
                )
            )
        elif row["contract_release_sha256"] != release.sha256:
            if row["contract_release_sha256"] != args.expected_previous_candidate_sha256:
                raise ValueError("candidate_contract_changed_create_new_baseline_explicitly")
            connection.execute(text("ALTER TABLE ops.database_baseline DISABLE TRIGGER USER"))
            connection.execute(
                update(table)
                .where(table.c.database_baseline_id == row["database_baseline_id"])
                .values(
                    **identity,
                    baseline_fingerprint=sha256_hexdigest(identity),
                    activated_at=datetime.now(UTC),
                )
            )
            connection.execute(text("ALTER TABLE ops.database_baseline ENABLE TRIGGER USER"))
        connection.exec_driver_sql(
            (ROOT / "v0.26/migrations/product_version_release.sql").read_text(encoding="utf-8-sig")
        )
    V024BaselineRepository(engine).register_dataset_definitions(
        DataContractsCatalog.model_validate_json(
            release.component_path("data_contracts").read_bytes()
        ),
        contract_release_sha256=release.sha256,
        data_contract_sha256=release.component_sha256("data_contracts"),
    )
    from dataclasses import asdict

    management = ProductManagementService(
        create_engine(active["database_url"]),
        product_root=Path(active["output_root"]) / "product-evidence",
    )
    products = [asdict(p) for p in management.list()]
    (OUT / "s6-original-products.json").write_text(
        json.dumps(products, default=str, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            {"backup": "verified", "candidate_database": DATABASE_NAME, "products": len(products)}
        )
    )
    destination = OUT / "s6-runtime"
    for name in ("asset-data", "product-evidence"):
        target = destination / name
        marker = destination / (name + ".copied")
        if not marker.exists():
            print("Copying", name, flush=True)
            shutil.copytree(Path(active["output_root"]) / name, target, dirs_exist_ok=True)
            marker.write_text("Copied from verified v0.25 snapshot", encoding="utf-8")


if __name__ == "__main__":
    main()
