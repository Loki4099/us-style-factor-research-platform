"""Bind the database baseline to corrected market-environment routing.

Revision ID: 20260908_012_env_routing
Revises: 20260908_011_product_persistence
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op

from style_rotation.core.canonical import sha256_hexdigest

revision = "20260908_012_env_routing"
down_revision = "20260908_011_product_persistence"
branch_labels = None
depends_on = None

CURRENT_CONTRACT_RELEASE_SHA256 = (
    "01596e6e426cd696024764dfb00f5c0e8dd04548c39e0ad59587872fed3009cf"
)
PREVIOUS_CONTRACT_RELEASE_SHA256 = (
    "a6bdca97538247c79fa77cf4ddd87905eac85fc6f7c69b5826fbef39dec76d28"
)


def upgrade() -> None:
    _replace_contract_identity(CURRENT_CONTRACT_RELEASE_SHA256)


def downgrade() -> None:
    _replace_contract_identity(PREVIOUS_CONTRACT_RELEASE_SHA256)


def _replace_contract_identity(contract_release_sha256: str) -> None:
    document = {
        "release_key": "MigratoryBird-v0.24",
        "system_version": "0.24.0",
        "alembic_revision": "20260903_001_v024_baseline",
        "contract_release_sha256": contract_release_sha256,
    }
    bind = op.get_bind()
    op.execute("ALTER TABLE ops.database_baseline DISABLE TRIGGER USER")
    result = bind.execute(
        sa.text(
            """
            UPDATE ops.database_baseline
               SET database_baseline_id = :database_baseline_id,
                   contract_release_sha256 = :contract_release_sha256,
                   baseline_fingerprint = :baseline_fingerprint
             WHERE release_key = :release_key
               AND system_version = :system_version
            """
        ),
        {
            **document,
            "database_baseline_id": uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"MigratoryBird-v0.24:database-baseline:{contract_release_sha256}",
            ),
            "baseline_fingerprint": sha256_hexdigest(document),
        },
    )
    op.execute("ALTER TABLE ops.database_baseline ENABLE TRIGGER USER")
    if result.rowcount != 1:
        raise RuntimeError("v024_environment_routing_baseline_identity_is_missing")
