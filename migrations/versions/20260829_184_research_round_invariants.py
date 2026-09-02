# ruff: noqa: E501
"""Enforce one canonical Research Round ownership path.

Revision ID: 20260829_184_round_invariants
Revises: 20260829_183_product_purge
"""

from alembic import op

revision = "20260829_184_round_invariants"
down_revision = "20260829_183_product_purge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS v022_revision_round_round_idx
          ON workspace.v022_graph_draft_revision_round(research_round_id);
        CREATE INDEX IF NOT EXISTS v022_launch_batch_round_round_idx
          ON experiment.v022_suite_launch_batch_round(research_round_id);

        CREATE TABLE ops.v023_research_round_repair_audit (
          repair_id uuid PRIMARY KEY,
          repair_key text NOT NULL UNIQUE CHECK (btrim(repair_key) <> ''),
          reason_code text NOT NULL CHECK (btrim(reason_code) <> ''),
          preimage_document jsonb NOT NULL,
          result_document jsonb NOT NULL,
          applied_by text NOT NULL CHECK (btrim(applied_by) <> ''),
          applied_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TRIGGER reject_v023_round_repair_audit_mutation
          BEFORE UPDATE OR DELETE ON ops.v023_research_round_repair_audit
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();

        CREATE OR REPLACE FUNCTION workspace.validate_v022_research_round_root()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE clone_source uuid;
        BEGIN
          SELECT cloned_from_graph_draft_id INTO clone_source
            FROM workspace.v022_graph_draft
           WHERE graph_draft_id=NEW.root_graph_draft_id;
          IF NOT FOUND THEN
            RAISE EXCEPTION 'Research Round root Graph Draft does not exist';
          END IF;
          IF clone_source IS NOT NULL THEN
            RAISE EXCEPTION 'Research Round root cannot be an execution clone';
          END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER validate_v022_research_round_root
          BEFORE INSERT OR UPDATE OF root_graph_draft_id
          ON workspace.v022_research_round
          FOR EACH ROW EXECUTE FUNCTION workspace.validate_v022_research_round_root();

        CREATE OR REPLACE FUNCTION workspace.validate_v022_revision_round_binding()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE clone_source uuid;
        DECLARE clone_revision integer;
        DECLARE source_round uuid;
        DECLARE round_root uuid;
        BEGIN
          SELECT cloned_from_graph_draft_id,cloned_from_revision
            INTO clone_source,clone_revision
            FROM workspace.v022_graph_draft
           WHERE graph_draft_id=NEW.graph_draft_id;
          SELECT root_graph_draft_id INTO round_root
            FROM workspace.v022_research_round
           WHERE research_round_id=NEW.research_round_id;
          IF clone_source IS NULL THEN
            IF round_root IS DISTINCT FROM NEW.graph_draft_id THEN
              RAISE EXCEPTION 'Root Graph Draft revision must bind to its own Research Round';
            END IF;
          ELSE
            SELECT research_round_id INTO source_round
              FROM workspace.v022_graph_draft_revision_round
             WHERE graph_draft_id=clone_source AND revision=clone_revision;
            IF source_round IS NULL OR source_round IS DISTINCT FROM NEW.research_round_id THEN
              RAISE EXCEPTION 'Execution clone revision must share its source Research Round';
            END IF;
          END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER validate_v022_revision_round_binding
          BEFORE INSERT OR UPDATE OF graph_draft_id,revision,research_round_id
          ON workspace.v022_graph_draft_revision_round
          FOR EACH ROW EXECUTE FUNCTION workspace.validate_v022_revision_round_binding();

        CREATE OR REPLACE FUNCTION workspace.guard_v022_graph_draft_clone_identity()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF ROW(NEW.cloned_from_graph_draft_id,NEW.cloned_from_revision) IS DISTINCT FROM
             ROW(OLD.cloned_from_graph_draft_id,OLD.cloned_from_revision) THEN
            RAISE EXCEPTION 'Graph Draft clone source identity is immutable';
          END IF;
          RETURN NEW;
        END $$;
        CREATE TRIGGER guard_v022_graph_draft_clone_identity
          BEFORE UPDATE ON workspace.v022_graph_draft
          FOR EACH ROW EXECUTE FUNCTION workspace.guard_v022_graph_draft_clone_identity();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER guard_v022_graph_draft_clone_identity
          ON workspace.v022_graph_draft;
        DROP FUNCTION workspace.guard_v022_graph_draft_clone_identity();
        DROP TRIGGER validate_v022_revision_round_binding
          ON workspace.v022_graph_draft_revision_round;
        DROP FUNCTION workspace.validate_v022_revision_round_binding();
        DROP TRIGGER validate_v022_research_round_root
          ON workspace.v022_research_round;
        DROP FUNCTION workspace.validate_v022_research_round_root();
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM ops.v023_research_round_repair_audit) THEN
            RAISE EXCEPTION 'Cannot downgrade recorded Research Round repairs';
          END IF;
        END $$;
        DROP TRIGGER reject_v023_round_repair_audit_mutation
          ON ops.v023_research_round_repair_audit;
        DROP TABLE ops.v023_research_round_repair_audit;
        DROP INDEX experiment.v022_launch_batch_round_round_idx;
        DROP INDEX workspace.v022_revision_round_round_idx;
        """
    )
