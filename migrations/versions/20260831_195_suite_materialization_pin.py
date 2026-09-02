"""Pin exact immutable materializations to one Research Suite.

Revision ID: 20260831_195_suite_mat_pin
Revises: 20260831_194_daily_bar_stats
"""

from alembic import op

revision = "20260831_195_suite_mat_pin"
down_revision = "20260831_194_daily_bar_stats"
branch_labels = None
depends_on = None

_MATERIALIZATION_PURGE_TABLES = (
    ("experiment", "v023_suite_materialization_binding"),
    ("workspace", "v023_graph_factor_materialization_binding"),
    ("workspace", "v023_graph_signal_materialization_binding"),
)


def _extend_research_purge_allowlist() -> None:
    values = ",".join(
        f"('{schema_name}','{table_name}')"
        for schema_name, table_name in _MATERIALIZATION_PURGE_TABLES
    )
    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION lineage.v023_materialization_purge_row_allowed(
          target_schema text,target_table text,target_row jsonb
        ) RETURNS boolean LANGUAGE plpgsql AS $$
        DECLARE permitted boolean := false;
        BEGIN
          IF current_setting('style_rotation.research_purge', true) IS DISTINCT FROM
               'v0.23-research-purge' OR
             to_regclass('pg_temp.research_purge_row_allowlist') IS NULL OR
             (target_schema,target_table) NOT IN ({values}) THEN
            RETURN false;
          END IF;
          EXECUTE
            'SELECT EXISTS (SELECT 1 FROM pg_temp.research_purge_row_allowlist '
            'WHERE schema_name=$1 AND table_name=$2 '
            'AND row_fingerprint=md5($3::text) AND row_document=$3)'
            INTO permitted USING target_schema,target_table,target_row;
          RETURN permitted;
        END $$;

        CREATE OR REPLACE FUNCTION lineage.reject_v023_materialization_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' AND lineage.v023_materialization_purge_row_allowed(
               TG_TABLE_SCHEMA,TG_TABLE_NAME,to_jsonb(OLD)
             ) THEN RETURN OLD; END IF;
          RAISE EXCEPTION '% records are append-only', TG_TABLE_NAME;
        END $$;
        """
    )


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE workspace.v023_graph_factor_materialization_binding
          ADD CONSTRAINT uq_v023_factor_binding_suite_identity
          UNIQUE (
            graph_factor_materialization_binding_id,
            compiled_research_graph_id,requested_start,evaluation_end
          );
        ALTER TABLE workspace.v023_graph_signal_materialization_binding
          ADD CONSTRAINT uq_v023_signal_binding_suite_identity
          UNIQUE (
            graph_signal_materialization_binding_id,
            compiled_research_graph_id,requested_start,evaluation_end
          );

        CREATE TABLE experiment.v023_suite_materialization_binding (
          suite_materialization_binding_id uuid PRIMARY KEY,
          research_suite_id uuid NOT NULL UNIQUE
            REFERENCES experiment.v022_research_suite,
          compiled_research_graph_id uuid NOT NULL
            REFERENCES workspace.compiled_research_graph,
          evaluation_cohort_version_id uuid
            REFERENCES experiment.v022_evaluation_cohort_version,
          requested_start date NOT NULL,
          evaluation_end date NOT NULL,
          graph_factor_materialization_binding_id uuid NOT NULL,
          graph_signal_materialization_binding_id uuid,
          context_source_fingerprint char(64),
          created_by varchar(160) NOT NULL CHECK (btrim(created_by)<>''),
          created_at timestamptz NOT NULL DEFAULT now(),
          CHECK (requested_start<=evaluation_end),
          CHECK (
            context_source_fingerprint IS NULL OR
            context_source_fingerprint ~ '^[0-9a-f]{64}$'
          ),
          FOREIGN KEY (
            graph_factor_materialization_binding_id,
            compiled_research_graph_id,requested_start,evaluation_end
          ) REFERENCES workspace.v023_graph_factor_materialization_binding (
            graph_factor_materialization_binding_id,
            compiled_research_graph_id,requested_start,evaluation_end
          ),
          FOREIGN KEY (
            graph_signal_materialization_binding_id,
            compiled_research_graph_id,requested_start,evaluation_end
          ) REFERENCES workspace.v023_graph_signal_materialization_binding (
            graph_signal_materialization_binding_id,
            compiled_research_graph_id,requested_start,evaluation_end
          )
        );
        CREATE INDEX ix_v023_suite_materialization_graph
          ON experiment.v023_suite_materialization_binding
            (compiled_research_graph_id,requested_start,evaluation_end);
        CREATE TRIGGER trg_v023_suite_materialization_append_only
          BEFORE UPDATE OR DELETE
          ON experiment.v023_suite_materialization_binding
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        """
    )
    _extend_research_purge_allowlist()
    op.execute(
        """
        DROP TRIGGER trg_v023_graph_factor_binding_append_only
          ON workspace.v023_graph_factor_materialization_binding;
        CREATE TRIGGER trg_v023_graph_factor_binding_append_only
          BEFORE UPDATE OR DELETE
          ON workspace.v023_graph_factor_materialization_binding
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_v023_materialization_mutation();
        DROP TRIGGER trg_v023_graph_signal_binding_append_only
          ON workspace.v023_graph_signal_materialization_binding;
        CREATE TRIGGER trg_v023_graph_signal_binding_append_only
          BEFORE UPDATE OR DELETE
          ON workspace.v023_graph_signal_materialization_binding
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_v023_materialization_mutation();
        DROP TRIGGER trg_v023_suite_materialization_append_only
          ON experiment.v023_suite_materialization_binding;
        CREATE TRIGGER trg_v023_suite_materialization_append_only
          BEFORE UPDATE OR DELETE
          ON experiment.v023_suite_materialization_binding
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_v023_materialization_mutation();
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER trg_v023_graph_factor_binding_append_only
          ON workspace.v023_graph_factor_materialization_binding;
        CREATE TRIGGER trg_v023_graph_factor_binding_append_only
          BEFORE UPDATE OR DELETE
          ON workspace.v023_graph_factor_materialization_binding
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        DROP TRIGGER trg_v023_graph_signal_binding_append_only
          ON workspace.v023_graph_signal_materialization_binding;
        CREATE TRIGGER trg_v023_graph_signal_binding_append_only
          BEFORE UPDATE OR DELETE
          ON workspace.v023_graph_signal_materialization_binding
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        DROP TABLE experiment.v023_suite_materialization_binding;
        ALTER TABLE workspace.v023_graph_signal_materialization_binding
          DROP CONSTRAINT uq_v023_signal_binding_suite_identity;
        ALTER TABLE workspace.v023_graph_factor_materialization_binding
          DROP CONSTRAINT uq_v023_factor_binding_suite_identity;
        DROP FUNCTION lineage.reject_v023_materialization_mutation();
        DROP FUNCTION lineage.v023_materialization_purge_row_allowed(text,text,jsonb);
        """
    )
