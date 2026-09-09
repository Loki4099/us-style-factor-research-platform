"""Bind the database baseline to the corrected v0.24 Product contract.

Revision ID: 20260908_010_product_contract
Revises: 20260908_009_contract_freeze
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op

from style_rotation.core.canonical import sha256_hexdigest

revision = "20260908_010_product_contract"
down_revision = "20260908_009_contract_freeze"
branch_labels = None
depends_on = None

CURRENT_CONTRACT_RELEASE_SHA256 = "a6bdca97538247c79fa77cf4ddd87905eac85fc6f7c69b5826fbef39dec76d28"
PREVIOUS_CONTRACT_RELEASE_SHA256 = (
    "bf7e9ac31034ee6a3281c8ec9feb22f8bc8f5c56fbb37c8c85956000d8dc1fc1"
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
        raise RuntimeError("v024_product_contract_baseline_identity_is_missing")
