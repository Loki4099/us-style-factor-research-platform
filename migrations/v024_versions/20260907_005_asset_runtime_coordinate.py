"""Replace descriptive asset classifications with the runtime coordinate.

Revision ID: 20260907_005_asset_runtime
Revises: 20260907_004_asset_state
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op

from style_rotation.core.canonical import sha256_hexdigest

revision = "20260907_005_asset_runtime"
down_revision = "20260907_004_asset_state"
branch_labels = None
depends_on = None

CONTRACT_RELEASE_SHA256 = (
    "ce364f0288af8c37bdc3fc37f95ce535988c77767a28e3903c7aa9bb6206e22e"
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    security_columns = {
        item["name"] for item in inspector.get_columns("security", schema="catalog")
    }
    listing_columns = {
        item["name"] for item in inspector.get_columns("listing", schema="catalog")
    }
    # A fresh v0.24 database is created from the current baseline metadata.
    if "instrument_family" in security_columns and "market_key" in listing_columns:
        return

    op.add_column(
        "security",
        sa.Column("instrument_family", sa.String(length=64), nullable=True),
        schema="catalog",
    )
    op.add_column(
        "listing",
        sa.Column("market_key", sa.String(length=32), nullable=True),
        schema="catalog",
    )
    op.execute("ALTER TABLE catalog.security DISABLE TRIGGER USER")
    op.execute("ALTER TABLE catalog.listing DISABLE TRIGGER USER")
    op.execute(
        """
        UPDATE catalog.security
           SET instrument_family = CASE
             WHEN instrument_type IN ('common_stock', 'stock', 'ordinary_share') THEN 'stock'
             WHEN instrument_type IN (
               'etf', 'equity_etf', 'sector_etf', 'treasury_etf',
               'exchange_traded_fund'
             ) THEN 'etf'
             ELSE NULL
           END
        """
    )
    op.execute(
        """
        UPDATE catalog.listing
           SET market_key = CASE
             WHEN currency = 'USD' AND calendar_key = 'XNYS' THEN 'US'
             ELSE NULL
           END
        """
    )
    op.execute("ALTER TABLE catalog.security ENABLE TRIGGER USER")
    op.execute("ALTER TABLE catalog.listing ENABLE TRIGGER USER")
    op.execute(
        """
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM catalog.security WHERE instrument_family IS NULL) THEN
            RAISE EXCEPTION 'v024_asset_runtime_migration_has_unknown_instrument_family';
          END IF;
          IF EXISTS (SELECT 1 FROM catalog.listing WHERE market_key IS NULL) THEN
            RAISE EXCEPTION 'v024_asset_runtime_migration_has_unknown_market_key';
          END IF;
        END $$
        """
    )
    op.alter_column("security", "instrument_family", nullable=False, schema="catalog")
    op.alter_column("listing", "market_key", nullable=False, schema="catalog")
    op.create_check_constraint(
        "ck_security_instrument_family_key",
        "security",
        "instrument_family ~ '^[a-z][a-z0-9_]{1,63}$'",
        schema="catalog",
    )
    op.create_check_constraint(
        "ck_listing_market_key",
        "listing",
        "market_key ~ '^[A-Z][A-Z0-9_]{1,31}$'",
        schema="catalog",
    )
    op.create_check_constraint(
        "ck_listing_currency",
        "listing",
        "currency ~ '^[A-Z]{3}$'",
        schema="catalog",
    )
    op.drop_column("security", "asset_class", schema="catalog")
    op.drop_column("security", "instrument_type", schema="catalog")
    _replace_baseline_contract_identity()


def _replace_baseline_contract_identity() -> None:
    """Bind an upgraded database to the one current v0.24 contract release."""

    document = {
        "release_key": "MigratoryBird-v0.24",
        "system_version": "0.24.0",
        "alembic_revision": "20260903_001_v024_baseline",
        "contract_release_sha256": CONTRACT_RELEASE_SHA256,
    }
    op.execute("ALTER TABLE ops.database_baseline DISABLE TRIGGER USER")
    bind = op.get_bind()
    bind.execute(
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
                f"MigratoryBird-v0.24:database-baseline:{CONTRACT_RELEASE_SHA256}",
            ),
            "baseline_fingerprint": sha256_hexdigest(document),
        },
    )
    op.execute("ALTER TABLE ops.database_baseline ENABLE TRIGGER USER")


def downgrade() -> None:
    op.add_column(
        "security",
        sa.Column("asset_class", sa.String(length=64), nullable=True),
        schema="catalog",
    )
    op.add_column(
        "security",
        sa.Column("instrument_type", sa.String(length=64), nullable=True),
        schema="catalog",
    )
    op.execute("ALTER TABLE catalog.security DISABLE TRIGGER USER")
    op.execute(
        """
        UPDATE catalog.security
           SET asset_class = CASE
                 WHEN instrument_family = 'stock' THEN 'equity'
                 WHEN instrument_family = 'etf' THEN 'equity'
                 ELSE instrument_family
               END,
               instrument_type = CASE
                 WHEN instrument_family = 'stock' THEN 'common_stock'
                 WHEN instrument_family = 'etf' THEN 'equity_etf'
                 ELSE instrument_family
               END
        """
    )
    op.execute("ALTER TABLE catalog.security ENABLE TRIGGER USER")
    op.alter_column("security", "asset_class", nullable=False, schema="catalog")
    op.alter_column("security", "instrument_type", nullable=False, schema="catalog")
    op.drop_constraint("ck_listing_currency", "listing", schema="catalog", type_="check")
    op.drop_constraint("ck_listing_market_key", "listing", schema="catalog", type_="check")
    op.drop_constraint(
        "ck_security_instrument_family_key", "security", schema="catalog", type_="check"
    )
    op.drop_column("listing", "market_key", schema="catalog")
    op.drop_column("security", "instrument_family", schema="catalog")
