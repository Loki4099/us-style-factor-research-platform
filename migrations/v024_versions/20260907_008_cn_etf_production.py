"""Bind the reviewed CN ETF pools and production routing contract.

Revision ID: 20260907_008_cn_etf_production
Revises: 20260907_007_market_result
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op

from style_rotation.core.canonical import sha256_hexdigest

revision = "20260907_008_cn_etf_production"
down_revision = "20260907_007_market_result"
branch_labels = None
depends_on = None

CURRENT_CONTRACT_RELEASE_SHA256 = (
    "f991b61b6dd0d07a12cb2b532c92d16bea200f3addf4b25c40e33133ea3efb12"
)
PREVIOUS_CONTRACT_RELEASE_SHA256 = (
    "05c3fca8916d6186a9a413ff94cc82425169eae33235894e48bd144b2b049df6"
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
        raise RuntimeError("v024_cn_etf_production_baseline_identity_is_missing")
