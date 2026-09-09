"""Resolve reviewed legacy successor identities onto v0.24 Securities.

Revision ID: 20260908_014_lifecycle_alias
Revises: 20260908_013_model_presets
"""

from __future__ import annotations

import uuid

import sqlalchemy as sa
from alembic import op

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.persistence.v024_schema import V024_METADATA

revision = "20260908_014_lifecycle_alias"
down_revision = "20260908_013_model_presets"
branch_labels = None
depends_on = None

_PROVIDER_KEY = "migratorybird_v022_lifecycle_evidence"
_IDENTIFIER_TYPE = "legacy_security_sid"

_ALIASES = (
    (
        "twx_att_cash_stock_merger_2018",
        "3f59446d-34f8-5b17-9adc-298fed5d586e",
        "608a82e1-c76d-5dd0-8a28-0e7bff856dc8",
    ),
    (
        "aet_cvs_cash_stock_merger_2018",
        "e374274d-3454-5074-8564-21bdc4f6adab",
        "7cbb9c33-dd1d-5901-b93d-f30faaa8d24f",
    ),
    (
        "esrx_cigna_cash_stock_merger_2018",
        "0f476e9d-2e6b-5a23-b1c7-2354e5d84d8a",
        "74f27d95-f9ba-59e0-a89b-995166099660",
    ),
    (
        "scg_dominion_stock_merger_2019",
        "a88d1a9b-9e34-5fff-a50c-0421f2d03e67",
        "34e35dbe-cab6-5310-886f-e3b8d18e827f",
    ),
    (
        "lll_l3harris_stock_merger_2019",
        "f5a9ea17-83ad-579d-8cf1-74ef26b95d57",
        "a3bdef0c-4e6f-5980-a3cc-86c83278114d",
    ),
    (
        "tss_global_payments_stock_merger_2019",
        "be2d1c14-3584-5424-a6dd-916f86e9d912",
        "e62b41ba-cbbe-5dfa-a1ad-68e9eaf2e518",
    ),
)


def upgrade() -> None:
    table = V024_METADATA.tables["catalog.identifier_interval"]
    security_table = V024_METADATA.tables["catalog.security"]
    bind = op.get_bind()
    canonical_security_ids = tuple(uuid.UUID(item[2]) for item in _ALIASES)
    existing_security_ids = set(
        bind.execute(
            sa.select(security_table.c.security_sid).where(
                security_table.c.security_sid.in_(canonical_security_ids)
            )
        ).scalars()
    )
    rows = []
    for event_key, legacy_security_sid, canonical_security_sid in _ALIASES:
        canonical_id = uuid.UUID(canonical_security_sid)
        # Security identities are published from qualified Asset evidence, not
        # fabricated by a schema migration.  A clean database therefore has no
        # aliases to attach yet, while an incremental deployment attaches only
        # aliases whose canonical target already exists.
        if canonical_id not in existing_security_ids:
            continue
        evidence = {
            "schema": "migratory_bird.lifecycle_successor_identity_alias.v0.24",
            "event_key": event_key,
            "source_provider": _PROVIDER_KEY,
            "source_target_security_id": legacy_security_sid,
            "canonical_target_security_id": canonical_security_sid,
            "review_state": "reviewed_exact_successor_symbol",
        }
        rows.append(
            {
                "identifier_interval_id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"MigratoryBird-v0.24:lifecycle-successor:{legacy_security_sid}",
                ),
                "security_sid": canonical_id,
                "listing_sid": None,
                "provider_key": _PROVIDER_KEY,
                "identifier_type": _IDENTIFIER_TYPE,
                "identifier_value": legacy_security_sid,
                "valid_from": None,
                "valid_to": None,
                "evidence_fingerprint": sha256_hexdigest(evidence),
            }
        )
    if rows:
        op.bulk_insert(table, rows)


def downgrade() -> None:
    bind = op.get_bind()
    op.execute("ALTER TABLE catalog.identifier_interval DISABLE TRIGGER USER")
    bind.execute(
        sa.text(
            "DELETE FROM catalog.identifier_interval "
            "WHERE provider_key = :provider_key AND identifier_type = :identifier_type"
        ),
        {"provider_key": _PROVIDER_KEY, "identifier_type": _IDENTIFIER_TYPE},
    )
    op.execute("ALTER TABLE catalog.identifier_interval ENABLE TRIGGER USER")
