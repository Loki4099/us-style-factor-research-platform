# ruff: noqa: E501
"""Bind every Batch child Suite to one immutable ranking finalization.

Revision ID: 20260830_188_suite_ranking
Revises: 20260830_187_unified_defense
"""

from alembic import op

revision = "20260830_188_suite_ranking"
down_revision = "20260830_187_unified_defense"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        CREATE TABLE experiment.v023_suite_ranking_finalization (
          research_suite_id uuid PRIMARY KEY
            REFERENCES experiment.v022_research_suite(research_suite_id),
          suite_launch_batch_id uuid NOT NULL
            REFERENCES experiment.v022_suite_launch_batch(suite_launch_batch_id),
          research_round_id uuid NOT NULL
            REFERENCES workspace.v022_research_round(research_round_id),
          evaluation_cohort_version_id uuid NOT NULL
            REFERENCES experiment.v022_evaluation_cohort_version(evaluation_cohort_version_id),
          frequency varchar(16) NOT NULL CHECK (frequency IN ('weekly','monthly')),
          publication_ordinal integer NOT NULL CHECK (publication_ordinal > 0),
          publication_outcome varchar(16) NOT NULL
            CHECK (publication_outcome IN ('published','not_rankable')),
          ranking_cohort_release_id uuid
            REFERENCES experiment.v022_ranking_cohort_release(ranking_cohort_release_id),
          ranking_cohort_artifact_id uuid REFERENCES lineage.artifact(artifact_id),
          release_fingerprint varchar(64)
            CHECK (release_fingerprint IS NULL OR release_fingerprint ~ '^[0-9a-f]{64}$'),
          eligible_member_count integer NOT NULL CHECK (eligible_member_count >= 0),
          evidence_closure_fingerprint varchar(64) NOT NULL
            CHECK (evidence_closure_fingerprint ~ '^[0-9a-f]{64}$'),
          reason_codes jsonb NOT NULL DEFAULT '[]'::jsonb
            CHECK (jsonb_typeof(reason_codes)='array'),
          finalization_fingerprint varchar(64) NOT NULL UNIQUE
            CHECK (finalization_fingerprint ~ '^[0-9a-f]{64}$'),
          finalized_by varchar(160) NOT NULL CHECK (btrim(finalized_by)<>''),
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (research_round_id,frequency,publication_ordinal),
          CHECK (
            (publication_outcome='published' AND eligible_member_count > 0
             AND ranking_cohort_release_id IS NOT NULL
             AND ranking_cohort_artifact_id IS NOT NULL
             AND release_fingerprint IS NOT NULL
             AND reason_codes='[]'::jsonb)
            OR
            (publication_outcome='not_rankable' AND eligible_member_count=0
             AND ranking_cohort_release_id IS NULL
             AND ranking_cohort_artifact_id IS NULL
             AND release_fingerprint IS NULL
             AND jsonb_array_length(reason_codes)>0)
          )
        );

        CREATE INDEX ix_v023_suite_ranking_finalization_scope
          ON experiment.v023_suite_ranking_finalization
          (research_round_id,frequency,publication_ordinal DESC);

        CREATE FUNCTION experiment.guard_v023_suite_ranking_finalization_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP='DELETE' AND
             current_setting('style_rotation.research_purge',true)=
               'v0.23-research-purge' THEN
            RETURN OLD;
          END IF;
          RAISE EXCEPTION 'v0.23 Suite Ranking finalization is append-only';
        END;
        $$;

        CREATE TRIGGER reject_v023_suite_ranking_finalization_mutation
          BEFORE UPDATE OR DELETE ON experiment.v023_suite_ranking_finalization
          FOR EACH ROW EXECUTE FUNCTION
            experiment.guard_v023_suite_ranking_finalization_mutation();

        CREATE FUNCTION experiment.validate_v023_suite_ranking_finalization()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE identity record;
        BEGIN
          SELECT child.suite_launch_batch_id,batch_round.research_round_id,
                 cohort.evaluation_cohort_version_id,cohort.frequency
            INTO identity
            FROM experiment.v022_suite_launch_batch_child child
            JOIN experiment.v022_suite_launch_batch_round batch_round
              USING (suite_launch_batch_id)
            JOIN experiment.v022_research_suite_evaluation_cohort_binding cohort
              ON cohort.research_suite_id=child.research_suite_id
           WHERE child.research_suite_id=NEW.research_suite_id;
          IF identity IS NULL OR
             identity.suite_launch_batch_id IS DISTINCT FROM NEW.suite_launch_batch_id OR
             identity.research_round_id IS DISTINCT FROM NEW.research_round_id OR
             identity.evaluation_cohort_version_id IS DISTINCT FROM NEW.evaluation_cohort_version_id OR
             identity.frequency IS DISTINCT FROM NEW.frequency THEN
            RAISE EXCEPTION 'Suite ranking finalization identity mismatch';
          END IF;
          IF NEW.publication_outcome='published' AND NOT EXISTS (
            SELECT 1
              FROM experiment.v022_ranking_cohort_release release
              JOIN experiment.v022_ranking_cohort_release_round round_binding
                USING (ranking_cohort_release_id)
             WHERE release.ranking_cohort_release_id=NEW.ranking_cohort_release_id
               AND release.artifact_id=NEW.ranking_cohort_artifact_id
               AND release.release_fingerprint=NEW.release_fingerprint
               AND release.evaluation_cohort_version_id=NEW.evaluation_cohort_version_id
               AND release.frequency=NEW.frequency
               AND round_binding.research_round_id=NEW.research_round_id
          ) THEN
            RAISE EXCEPTION 'Suite ranking finalization Release mismatch';
          END IF;
          RETURN NEW;
        END;
        $$;

        CREATE TRIGGER validate_v023_suite_ranking_finalization
          BEFORE INSERT ON experiment.v023_suite_ranking_finalization
          FOR EACH ROW EXECUTE FUNCTION experiment.validate_v023_suite_ranking_finalization();

        WITH suite_eligible AS (
          SELECT child.research_suite_id,child.suite_launch_batch_id,
                 batch_round.research_round_id,cohort.evaluation_cohort_version_id,
                 cohort.frequency,evidence.result_evidence_snapshot_id
            FROM experiment.v022_suite_launch_batch_child child
            JOIN experiment.v022_suite_launch_batch_round batch_round USING (suite_launch_batch_id)
            JOIN experiment.v022_research_suite_evaluation_cohort_binding cohort
              ON cohort.research_suite_id=child.research_suite_id
            JOIN experiment.v022_research_suite_graph_run_binding suite_run
              ON suite_run.research_suite_id=child.research_suite_id
            JOIN workspace.v022_graph_work_consumer consumer
              ON consumer.graph_run_id=suite_run.graph_run_id
            JOIN experiment.v022_portfolio_cell_runtime_result result
              ON result.graph_work_item_id=consumer.graph_work_item_id
            JOIN experiment.v022_result_evidence_snapshot evidence
              ON evidence.result_artifact_id=result.artifact_id
           WHERE evidence.quality_document->>'state'='passed'
             AND evidence.quality_document->>'outcome'='accepted'
        ), candidate AS (
          SELECT DISTINCT eligible.research_suite_id,eligible.suite_launch_batch_id,
                 eligible.research_round_id,eligible.evaluation_cohort_version_id,
                 eligible.frequency,release.ranking_cohort_release_id,
                 release.artifact_id,release.release_fingerprint,release.created_at,
                 count(*) OVER (PARTITION BY eligible.research_suite_id,release.ranking_cohort_release_id)
                   AS eligible_member_count
            FROM suite_eligible eligible
            JOIN experiment.v022_ranking_cohort_release release
              ON release.evaluation_cohort_version_id=eligible.evaluation_cohort_version_id
             AND release.frequency=eligible.frequency
            JOIN experiment.v022_ranking_cohort_release_round release_round
              ON release_round.ranking_cohort_release_id=release.ranking_cohort_release_id
             AND release_round.research_round_id=eligible.research_round_id
           WHERE NOT EXISTS (
             SELECT 1 FROM suite_eligible required
              WHERE required.research_suite_id=eligible.research_suite_id
                AND NOT EXISTS (
                  SELECT 1 FROM experiment.v022_ranking_cohort_member member
                   WHERE member.ranking_cohort_release_id=release.ranking_cohort_release_id
                     AND member.result_evidence_snapshot_id=required.result_evidence_snapshot_id
                )
           )
        ), unique_candidate AS (
          SELECT candidate.*
            FROM candidate
           WHERE (SELECT count(DISTINCT other.ranking_cohort_release_id)
                    FROM candidate other
                   WHERE other.research_suite_id=candidate.research_suite_id)=1
        ), numbered AS (
          SELECT unique_candidate.*,
                 row_number() OVER (
                   PARTITION BY research_round_id,frequency
                   ORDER BY created_at,ranking_cohort_release_id,research_suite_id
                 ) AS publication_ordinal
            FROM unique_candidate
        )
        INSERT INTO experiment.v023_suite_ranking_finalization (
          research_suite_id,suite_launch_batch_id,research_round_id,
          evaluation_cohort_version_id,frequency,publication_ordinal,
          publication_outcome,ranking_cohort_release_id,ranking_cohort_artifact_id,
          release_fingerprint,eligible_member_count,evidence_closure_fingerprint,
          reason_codes,finalization_fingerprint,finalized_by
        )
        SELECT research_suite_id,suite_launch_batch_id,research_round_id,
               evaluation_cohort_version_id,frequency,publication_ordinal,
               'published',ranking_cohort_release_id,artifact_id,release_fingerprint,
               eligible_member_count,
               encode(public.digest(
                 coalesce((SELECT string_agg(
                   eligible.result_evidence_snapshot_id::text,','
                   ORDER BY eligible.result_evidence_snapshot_id)
                   FROM suite_eligible eligible
                  WHERE eligible.research_suite_id=numbered.research_suite_id),''),
                 'sha256'),'hex'),
               '[]'::jsonb,
               encode(public.digest(research_suite_id::text || ':' ||
                 ranking_cohort_release_id::text || ':' || release_fingerprint,'sha256'),'hex'),
               'migration:20260830_188'
          FROM numbered
         GROUP BY research_suite_id,suite_launch_batch_id,research_round_id,
                  evaluation_cohort_version_id,frequency,publication_ordinal,
                  ranking_cohort_release_id,artifact_id,release_fingerprint,
                  eligible_member_count;
        """
    )


def downgrade() -> None:
    op.get_bind().exec_driver_sql(
        """
        DROP TRIGGER validate_v023_suite_ranking_finalization
          ON experiment.v023_suite_ranking_finalization;
        DROP FUNCTION experiment.validate_v023_suite_ranking_finalization();
        DROP TRIGGER reject_v023_suite_ranking_finalization_mutation
          ON experiment.v023_suite_ranking_finalization;
        DROP FUNCTION experiment.guard_v023_suite_ranking_finalization_mutation();
        DROP INDEX experiment.ix_v023_suite_ranking_finalization_scope;
        DROP TABLE experiment.v023_suite_ranking_finalization;
        """
    )
