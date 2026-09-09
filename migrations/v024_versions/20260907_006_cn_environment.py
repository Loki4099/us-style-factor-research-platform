"""Activate the v0.24 CN ETF market-environment contract identity.

Revision ID: 20260907_006_cn_environment
Revises: 20260907_005_asset_runtime
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op

from style_rotation.core.canonical import sha256_hexdigest

revision = "20260907_006_cn_environment"
down_revision = "20260907_005_asset_runtime"
branch_labels = None
depends_on = None

CURRENT_CONTRACT_RELEASE_SHA256 = (
    "31127eebdeed62b44c259116f300dab29ed960bd8702422f8309315f34f9079b"
)
PREVIOUS_CONTRACT_RELEASE_SHA256 = (
    "ce364f0288af8c37bdc3fc37f95ce535988c77767a28e3903c7aa9bb6206e22e"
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
        raise RuntimeError("v024_cn_environment_baseline_identity_is_missing")
