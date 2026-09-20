"""Exercise S6 product identity guards; every probe is rolled back."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, insert, select, text
from sqlalchemy.exc import DBAPIError

from style_rotation.persistence.v024_schema import V024_METADATA


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    active = json.loads((root / "deployment/active-runtime.json").read_bytes())
    url = active["database_url"].rsplit("/", 1)[0] + "/style_rotation_v026_s6"
    engine = create_engine(url)
    table = V024_METADATA.tables["product.product_version"]
    results = []
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) == "style_rotation_v026_s6"
        digest = connection.scalar(
            text(
                "SELECT contract_release_sha256 FROM ops.database_baseline "
                "WHERE release_key='MigratoryBird-v0.26'"
            )
        )
        original = dict(
            connection.execute(
                select(table).where(table.c.contract_release_sha256 == digest).limit(1)
            )
            .mappings()
            .one()
        )
        production_pool = connection.scalar(
            text(
                "SELECT asset_pool_revision_id FROM data.asset_pool_release "
                "WHERE usage_profile='production_current' LIMIT 1"
            )
        )
        for name, changes in (
            ("valid_research_identity", {}),
            ("wrong_contract", {"contract_release_sha256": "0" * 64}),
            ("wrong_product_key", {"stable_product_key": "mismatched_probe_key"}),
            ("production_as_research", {"research_asset_pool_revision_id": production_pool}),
        ):
            probe = dict(
                original,
                product_version_id=uuid4(),
                version_number=1000000,
                semantic_fingerprint=uuid4().hex + uuid4().hex,
            )
            probe.update(changes)
            transaction = connection.begin_nested()
            try:
                connection.execute(insert(table).values(**probe))
            except DBAPIError as error:
                assert changes and "product_version_requires_current_research_identity" in str(
                    error.orig
                )
                results.append({"probe": name, "status": "rejected_as_expected"})
            else:
                assert not changes
                results.append({"probe": name, "status": "accepted_then_rolled_back"})
            finally:
                transaction.rollback()
        connection.rollback()
    engine.dispose()
    (root / "reports/v0.26/s6-product-guards.json").write_text(
        json.dumps(results, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(results))


if __name__ == "__main__":
    main()
