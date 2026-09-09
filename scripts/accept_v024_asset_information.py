"""Accept complete, non-operational Asset information coverage in PostgreSQL."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from sqlalchemy import select

from style_rotation.catalog.asset_information import AssetInformationCatalog
from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.persistence.v024_schema import V024_METADATA

_INFORMATION = V024_METADATA.tables["catalog.asset_information"]
_SECURITY = V024_METADATA.tables["catalog.security"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", default=get_settings().database_url)
    parser.add_argument(
        "--catalog",
        type=Path,
        default=Path("evidence/v0.24/asset_information.v0.24.0.json"),
    )
    arguments = parser.parse_args()
    catalog = AssetInformationCatalog.from_path(arguments.catalog.resolve())
    engine = create_postgres_engine(arguments.database_url)
    try:
        with engine.connect() as connection:
            security_sids = set(connection.scalars(select(_SECURITY.c.security_sid)))
            rows = tuple(connection.execute(select(_INFORMATION)).mappings())
    finally:
        engine.dispose()
    information_sids = {row["security_sid"] for row in rows}
    missing = security_sids - information_sids
    orphaned = information_sids - security_sids
    invalid = [
        str(row["security_sid"])
        for row in rows
        if row["information_version"] != "0.24.0"
        or row["information_quality"] not in {"curated", "identity_only"}
        or row["classification_document"].get("classification_role")
        != "descriptive_only"
    ]
    gics_count = sum(
        row["classification_document"].get("classification_key")
        == "gics_company_reference"
        for row in rows
    )
    curated_non_gics_count = sum(
        row["information_quality"] == "curated"
        and row["classification_document"].get("classification_key")
        != "gics_company_reference"
        for row in rows
    )
    if (
        not security_sids
        or missing
        or orphaned
        or invalid
        or gics_count != len(catalog.stock_profiles)
        or curated_non_gics_count != len(catalog.profiles)
    ):
        raise RuntimeError(
            "v024_asset_information_acceptance_failed: "
            f"securities={len(security_sids)}, missing={len(missing)}, "
            f"orphaned={len(orphaned)}, invalid={len(invalid)}, "
            f"gics={gics_count}/{len(catalog.stock_profiles)}, "
            f"curated_profiles={curated_non_gics_count}/{len(catalog.profiles)}"
        )
    curated_count = sum(row["information_quality"] == "curated" for row in rows)
    print(
        json.dumps(
            {
                "status": "passed",
                "security_count": len(security_sids),
                "information_count": len(rows),
                "curated_count": curated_count,
                "gics_company_reference_count": gics_count,
                "curated_etf_profile_count": curated_non_gics_count,
                "identity_only_count": len(rows) - curated_count,
                "runtime_effect": "none",
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
