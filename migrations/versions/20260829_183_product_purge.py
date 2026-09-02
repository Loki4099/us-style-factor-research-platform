# ruff: noqa: E501
"""Permit explicitly scoped, transactional Product purges.

Revision ID: 20260829_183_product_purge
Revises: 20260828_182_source_proof
"""

from alembic import op

revision = "20260829_183_product_purge"
down_revision = "20260828_182_source_proof"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION lineage.reject_record_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' AND
               current_setting('style_rotation.product_purge', true) =
                   'v0.23-product-purge' AND
               TG_TABLE_SCHEMA IN ('product', 'lineage') THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION '% records are append-only', TG_TABLE_NAME;
        END;
        $$;

        CREATE OR REPLACE FUNCTION lineage.enforce_artifact_dependency() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            owner_id uuid;
            owner_status text;
            dependency_status text;
        BEGIN
            IF TG_OP = 'DELETE' AND
               current_setting('style_rotation.product_purge', true) =
                   'v0.23-product-purge' THEN
                RETURN OLD;
            END IF;
            owner_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.artifact_id ELSE NEW.artifact_id END;
            SELECT status INTO owner_status FROM lineage.artifact WHERE artifact_id = owner_id;
            IF owner_status <> 'draft' THEN
                RAISE EXCEPTION 'dependencies can only change while the owner is draft';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            SELECT status INTO dependency_status
            FROM lineage.artifact WHERE artifact_id = NEW.depends_on_artifact_id;
            IF dependency_status <> 'published' THEN
                RAISE EXCEPTION 'a dependency must be published before it can be referenced';
            END IF;
            IF EXISTS (
                WITH RECURSIVE reachable(artifact_id) AS (
                    SELECT NEW.depends_on_artifact_id
                    UNION
                    SELECT dependency.depends_on_artifact_id
                    FROM lineage.artifact_dependency dependency
                    JOIN reachable ON dependency.artifact_id = reachable.artifact_id
                    WHERE TG_OP <> 'UPDATE'
                       OR dependency.artifact_dependency_id <> OLD.artifact_dependency_id
                )
                SELECT 1 FROM reachable WHERE artifact_id = NEW.artifact_id
            ) THEN
                RAISE EXCEPTION 'artifact dependency would create a cycle';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE OR REPLACE FUNCTION product.reject_v023_recommendation_ledger_delete()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF current_setting('style_rotation.product_purge', true) =
               'v0.23-product-purge' THEN
            RETURN OLD;
          END IF;
          RAISE EXCEPTION 'Recommendation work ledger records cannot be deleted';
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION lineage.reject_record_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% records are append-only', TG_TABLE_NAME;
        END;
        $$;

        CREATE OR REPLACE FUNCTION lineage.enforce_artifact_dependency() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            owner_id uuid;
            owner_status text;
            dependency_status text;
        BEGIN
            owner_id := CASE WHEN TG_OP = 'DELETE' THEN OLD.artifact_id ELSE NEW.artifact_id END;
            SELECT status INTO owner_status FROM lineage.artifact WHERE artifact_id = owner_id;
            IF owner_status <> 'draft' THEN
                RAISE EXCEPTION 'dependencies can only change while the owner is draft';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            SELECT status INTO dependency_status
            FROM lineage.artifact WHERE artifact_id = NEW.depends_on_artifact_id;
            IF dependency_status <> 'published' THEN
                RAISE EXCEPTION 'a dependency must be published before it can be referenced';
            END IF;
            IF EXISTS (
                WITH RECURSIVE reachable(artifact_id) AS (
                    SELECT NEW.depends_on_artifact_id
                    UNION
                    SELECT dependency.depends_on_artifact_id
                    FROM lineage.artifact_dependency dependency
                    JOIN reachable ON dependency.artifact_id = reachable.artifact_id
                    WHERE TG_OP <> 'UPDATE'
                       OR dependency.artifact_dependency_id <> OLD.artifact_dependency_id
                )
                SELECT 1 FROM reachable WHERE artifact_id = NEW.artifact_id
            ) THEN
                RAISE EXCEPTION 'artifact dependency would create a cycle';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE OR REPLACE FUNCTION product.reject_v023_recommendation_ledger_delete()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'Recommendation work ledger records cannot be deleted';
        END $$;
        """
    )
