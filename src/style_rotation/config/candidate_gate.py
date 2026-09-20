"""Fail-closed candidate startup: current attestation and historical evidence are distinct."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from style_rotation.config.runtime_release import RuntimeContractRelease
from style_rotation.core.canonical import sha256_hexdigest

HISTORICAL_RELEASE = "99c0b3ecce6e8b103aa872657a2a136ead937bf10332ba836490cd9ac13c7a73"
HISTORICAL_REPORTS = {
    "deployment-products.json": "4de344418b13b950d4dcdd9490e4cd90c35729950a15acff6ed0da56b9e14ef2",
    "deployment-daily.json": "7fd6012cd7352512321974c27a89a27916ac1ee802c6260128108cf81385dab8",
}


def historical_deployment(root: Path) -> dict[str, Any]:
    documents: dict[str, dict[str, Any]] = {}
    for name, digest in HISTORICAL_REPORTS.items():
        payload = (root / "reports/v0.25" / name).read_bytes()
        if hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("candidate_historical_report_bytes_changed")
        document = json.loads(payload)
        if document["release_sha256"] != HISTORICAL_RELEASE:
            raise ValueError("candidate_historical_report_release_differs")
        documents[name] = document
    if not documents["deployment-daily.json"]["restart_api_repeat_passed"]:
        raise ValueError("candidate_historical_daily_acceptance_missing")
    return documents["deployment-products.json"]


def validate_baseline(row: dict[str, Any], release: RuntimeContractRelease) -> None:
    identity = {
        key: row[key]
        for key in ("release_key", "system_version", "alembic_revision", "contract_release_sha256")
    }
    if (
        row["release_key"] != release.manifest.release_key
        or row["system_version"] != release.manifest.contract_version
        or row["contract_release_sha256"] != release.sha256
        or row["baseline_fingerprint"] != sha256_hexdigest(identity)
    ):
        raise ValueError("candidate_current_database_contract_attestation_differs")


def validate_candidate_database(
    engine: Engine,
    release: RuntimeContractRelease,
    historical: dict[str, Any],
    *,
    expected_database: str = "style_rotation_v025_p1",
) -> None:
    with engine.connect() as connection:
        if connection.scalar(text("SELECT current_database()")) != expected_database:
            raise ValueError("isolated_candidate_database_required")
        row = (
            connection.execute(
                text("SELECT * FROM ops.database_baseline WHERE release_key=:key"),
                {"key": release.manifest.release_key},
            )
            .mappings()
            .one()
        )
        validate_baseline(dict(row), release)
        constraints = connection.execute(
            text("""SELECT c.conname, pg_get_constraintdef(c.oid)
            FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid
            JOIN pg_namespace n ON n.oid=t.relnamespace
            WHERE n.nspname='product'
              AND c.conname IN ('ck_product_version_schedule','ck_research_evidence_schedule')""")
        ).all()
        if len(constraints) != 2 or any(
            "'daily'" not in definition for _, definition in constraints
        ):
            raise ValueError("candidate_framework_schedule_migration_missing")
        versions = {
            str(row[0]): str(row[1])
            for row in connection.execute(
                text(
                    "SELECT product_version_id::text,contract_release_sha256 "
                    "FROM product.product_version"
                )
            )
        }
        for group in ("products", "parents"):
            for product in historical[group].values():
                version = product["product_version_id"]
                if version in versions and versions[version] != HISTORICAL_RELEASE:
                    raise ValueError("candidate_historical_product_version_relabelled")
