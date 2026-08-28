# ruff: noqa: E501
"""Add durable current Product Recommendation identity and recovery ledger.

Revision ID: 20260828_171_product_reco
Revises: 20260828_170_result_intervals
"""

from alembic import op

revision = "20260828_171_product_reco"
down_revision = "20260828_170_result_intervals"
branch_labels = None
depends_on = None


def _replace_product_input_validator_fragment(source: str, target: str) -> None:
    op.execute(
        f"""
        DO $migration$
        DECLARE definition text;
        BEGIN
          SELECT pg_get_functiondef(
                   'product.validate_v022_product_input_snapshot()'::regprocedure
                 ) INTO definition;
          IF position($source${source}$source$ IN definition)=0 THEN
            RAISE EXCEPTION 'Expected Product Input validator fragment is absent';
          END IF;
          definition := replace(
            definition,$source${source}$source$,$target${target}$target$
          );
          EXECUTE definition;
        END
        $migration$;
        """
    )


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE product.v023_product_recommendation (
          product_recommendation_id uuid PRIMARY KEY,
          artifact_id uuid NOT NULL UNIQUE REFERENCES lineage.artifact,
          product_enrollment_id uuid NOT NULL
            REFERENCES product.v022_product_enrollment,
          execution_version_id uuid NOT NULL REFERENCES product.v022_execution_version,
          source_kind varchar(32) NOT NULL CHECK (
            source_kind IN ('bootstrap_research','completed_oos_decision')
          ),
          source_product_decision_id uuid NULL
            REFERENCES product.v022_product_decision,
          source_product_input_snapshot_id uuid NOT NULL
            REFERENCES product.v022_product_input_snapshot,
          source_product_runtime_execution_id uuid NOT NULL
            REFERENCES product.v022_product_runtime_execution,
          source_merged_target_artifact_id uuid NOT NULL REFERENCES lineage.artifact,
          decision_session date NOT NULL,
          decision_cutoff_at timestamptz NOT NULL,
          data_known_at timestamptz NOT NULL,
          oos_eligible boolean NOT NULL,
          member_count integer NOT NULL CHECK (member_count>0),
          selected_risk_count integer NOT NULL CHECK (
            selected_risk_count>=0 AND selected_risk_count<=member_count
          ),
          recommendation_document jsonb NOT NULL CHECK (
            jsonb_typeof(recommendation_document)='object' AND
            recommendation_document<>'{}'::jsonb
          ),
          recommendation_fingerprint varchar(64) NOT NULL UNIQUE CHECK (
            recommendation_fingerprint ~ '^[0-9a-f]{64}$'
          ),
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (product_enrollment_id,decision_session),
          CHECK (
            (source_kind='bootstrap_research' AND
             source_product_decision_id IS NULL AND NOT oos_eligible) OR
            (source_kind='completed_oos_decision' AND
             source_product_decision_id IS NOT NULL AND oos_eligible)
          )
        );

        CREATE TABLE product.v023_product_recommendation_member (
          product_recommendation_id uuid NOT NULL
            REFERENCES product.v023_product_recommendation,
          ordinal integer NOT NULL CHECK (ordinal>=0),
          member_role varchar(16) NOT NULL CHECK (
            member_role IN ('risk','defense','reserve')
          ),
          security_id uuid NULL REFERENCES catalog.security,
          asset_key varchar(160) NOT NULL CHECK (btrim(asset_key)<>''),
          asset_registry_release_id uuid NULL
            REFERENCES catalog.asset_registry_release,
          security_profile_id uuid NULL REFERENCES catalog.security_profile,
          model_rank integer NULL CHECK (model_rank IS NULL OR model_rank>=1),
          model_score numeric NULL,
          selected boolean NOT NULL,
          retained_by_buffer boolean NOT NULL,
          target_weight numeric NOT NULL CHECK (target_weight>=0 AND target_weight<=1),
          member_document jsonb NOT NULL CHECK (jsonb_typeof(member_document)='object'),
          created_at timestamptz NOT NULL DEFAULT now(),
          PRIMARY KEY (product_recommendation_id,ordinal),
          UNIQUE (product_recommendation_id,member_role,asset_key),
          CHECK (
            (member_role IN ('risk','defense') AND security_id IS NOT NULL AND
             asset_registry_release_id IS NOT NULL AND security_profile_id IS NOT NULL) OR
            (member_role='reserve' AND security_id IS NULL AND
             asset_registry_release_id IS NULL AND security_profile_id IS NULL AND
             asset_key='__reserve__')
          ),
          CHECK (
            (member_role='risk' AND model_rank IS NOT NULL) OR
            (member_role<>'risk' AND model_rank IS NULL AND model_score IS NULL)
          ),
          CHECK (selected OR target_weight=0)
        );

        CREATE TABLE product.v023_recommendation_head_activation (
          recommendation_head_activation_id uuid PRIMARY KEY,
          product_enrollment_id uuid NOT NULL
            REFERENCES product.v022_product_enrollment,
          product_recommendation_id uuid NOT NULL UNIQUE
            REFERENCES product.v023_product_recommendation,
          previous_product_recommendation_id uuid NULL
            REFERENCES product.v023_product_recommendation,
          sequence_number integer NOT NULL CHECK (sequence_number>=1),
          effective_at timestamptz NOT NULL,
          activation_reason varchar(80) NOT NULL CHECK (btrim(activation_reason)<>''),
          activation_fingerprint varchar(64) NOT NULL UNIQUE CHECK (
            activation_fingerprint ~ '^[0-9a-f]{64}$'
          ),
          created_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (product_enrollment_id,sequence_number)
        );

        CREATE VIEW product.v023_current_recommendation_head AS
        SELECT DISTINCT ON (activation.product_enrollment_id)
               activation.product_enrollment_id,
               activation.product_recommendation_id,
               activation.recommendation_head_activation_id,
               activation.sequence_number,activation.effective_at,
               recommendation.artifact_id,recommendation.source_kind,
               recommendation.decision_session,
               recommendation.recommendation_fingerprint
          FROM product.v023_recommendation_head_activation activation
          JOIN product.v023_product_recommendation recommendation
            ON recommendation.product_recommendation_id=
               activation.product_recommendation_id
          JOIN lineage.artifact artifact
            ON artifact.artifact_id=recommendation.artifact_id
           AND artifact.status='published'
         ORDER BY activation.product_enrollment_id,
                  activation.sequence_number DESC,
                  activation.created_at DESC;

        CREATE TABLE product.v023_recommendation_work_item (
          recommendation_work_item_id uuid PRIMARY KEY,
          product_enrollment_id uuid NOT NULL
            REFERENCES product.v022_product_enrollment,
          cadence_session date NOT NULL,
          source_kind varchar(32) NOT NULL CHECK (
            source_kind IN ('bootstrap_research','completed_oos_decision')
          ),
          status varchar(16) NOT NULL CHECK (
            status IN ('pending','running','succeeded','failed')
          ),
          available_at timestamptz NOT NULL,
          next_attempt_at timestamptz NOT NULL,
          attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count>=0),
          lease_owner varchar(160) NULL,
          lease_expires_at timestamptz NULL,
          first_root_cause_code varchar(160) NULL,
          first_root_cause_document jsonb NULL,
          succeeded_recommendation_id uuid NULL
            REFERENCES product.v023_product_recommendation,
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (product_enrollment_id,cadence_session,source_kind),
          CHECK ((lease_owner IS NULL)=(lease_expires_at IS NULL)),
          CHECK ((first_root_cause_code IS NULL)=(first_root_cause_document IS NULL)),
          CHECK ((status='succeeded')=(succeeded_recommendation_id IS NOT NULL)),
          CHECK (status='running' OR lease_owner IS NULL)
        );
        CREATE INDEX ix_v023_recommendation_work_claim
          ON product.v023_recommendation_work_item(status,next_attempt_at,available_at);

        CREATE TABLE product.v023_recommendation_attempt (
          recommendation_attempt_id uuid PRIMARY KEY,
          recommendation_work_item_id uuid NOT NULL
            REFERENCES product.v023_recommendation_work_item,
          attempt_number integer NOT NULL CHECK (attempt_number>=1),
          status varchar(16) NOT NULL CHECK (
            status IN ('pending','running','succeeded','failed')
          ),
          worker_key varchar(160) NOT NULL CHECK (btrim(worker_key)<>''),
          started_at timestamptz NULL,
          completed_at timestamptz NULL,
          root_cause_code varchar(160) NULL,
          root_cause_document jsonb NULL,
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now(),
          UNIQUE (recommendation_work_item_id,attempt_number),
          CHECK ((root_cause_code IS NULL)=(root_cause_document IS NULL)),
          CHECK (status IN ('pending','running') OR completed_at IS NOT NULL),
          CHECK (status<>'failed' OR root_cause_code IS NOT NULL)
        );
        """
    )
    _replace_product_input_validator_fragment(
        "session_row.ordinal<first_row.ordinal OR",
        "(session_row.ordinal<first_row.ordinal AND NOT EXISTS (\n"
        "               SELECT 1 FROM product.v023_recommendation_work_item bootstrap\n"
        "                WHERE bootstrap.product_enrollment_id=NEW.product_enrollment_id\n"
        "                  AND bootstrap.cadence_session=session_row.session_date\n"
        "                  AND bootstrap.source_kind='bootstrap_research'\n"
        "                  AND bootstrap.status IN ('pending','running')\n"
        "             )) OR",
    )
    op.execute(
        """
        CREATE FUNCTION product.validate_v023_product_recommendation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE enrollment_row record; input_row record; runtime_row record;
                decision_row record;
        BEGIN
          PERFORM data.assert_artifact_draft(NEW.artifact_id);
          SELECT enrollment.execution_version_id,artifact.status
            INTO enrollment_row
            FROM product.v022_product_enrollment enrollment
            JOIN lineage.artifact artifact ON artifact.artifact_id=enrollment.artifact_id
           WHERE enrollment.product_enrollment_id=NEW.product_enrollment_id;
          SELECT input.product_enrollment_id,input.execution_version_id,
                 input.decision_cutoff_at,input.inputs_available_at
            INTO input_row
            FROM product.v022_product_input_snapshot input
           WHERE input.product_input_snapshot_id=NEW.source_product_input_snapshot_id;
          SELECT runtime.product_input_snapshot_id,runtime.decision_session_id,
                 runtime_artifact.status AS runtime_status,
                 merge_stage.artifact_id AS merged_target_artifact_id
            INTO runtime_row
            FROM product.v022_product_runtime_execution runtime
            JOIN lineage.artifact runtime_artifact
              ON runtime_artifact.artifact_id=runtime.artifact_id
            JOIN product.v022_product_runtime_stage merge_stage
              ON merge_stage.product_runtime_execution_id=
                 runtime.product_runtime_execution_id
             AND merge_stage.stage_kind='merge'
           WHERE runtime.product_runtime_execution_id=
                 NEW.source_product_runtime_execution_id;
          IF enrollment_row.status IS DISTINCT FROM 'published' OR
             enrollment_row.execution_version_id IS DISTINCT FROM NEW.execution_version_id OR
             input_row.product_enrollment_id IS DISTINCT FROM NEW.product_enrollment_id OR
             input_row.execution_version_id IS DISTINCT FROM NEW.execution_version_id OR
             runtime_row.product_input_snapshot_id IS DISTINCT FROM
               NEW.source_product_input_snapshot_id OR
             runtime_row.runtime_status IS DISTINCT FROM 'published' OR
             runtime_row.merged_target_artifact_id IS DISTINCT FROM
               NEW.source_merged_target_artifact_id OR
             NEW.decision_cutoff_at IS DISTINCT FROM input_row.decision_cutoff_at OR
             NEW.data_known_at < input_row.inputs_available_at THEN
            RAISE EXCEPTION 'Recommendation is not bound to one completed exact Product runtime';
          END IF;
          IF NOT EXISTS (
            SELECT 1 FROM lineage.artifact artifact
             WHERE artifact.artifact_id=NEW.source_merged_target_artifact_id
               AND artifact.status='published'
          ) THEN
            RAISE EXCEPTION 'Recommendation merged target must be published';
          END IF;
          IF NEW.source_kind='completed_oos_decision' THEN
            SELECT decision.product_enrollment_id,decision.decision_status,
                   decision.oos_eligible,binding.product_input_snapshot_id,
                   binding.product_runtime_execution_id,
                   decision.merged_target_artifact_id
              INTO decision_row
              FROM product.v022_product_decision decision
              JOIN product.v022_product_decision_runtime_binding binding
                ON binding.product_decision_id=decision.product_decision_id
             WHERE decision.product_decision_id=NEW.source_product_decision_id;
            IF decision_row.product_enrollment_id IS DISTINCT FROM
                 NEW.product_enrollment_id OR
               decision_row.decision_status IS DISTINCT FROM 'completed' OR
               decision_row.oos_eligible IS DISTINCT FROM true OR
               decision_row.product_input_snapshot_id IS DISTINCT FROM
                 NEW.source_product_input_snapshot_id OR
               decision_row.product_runtime_execution_id IS DISTINCT FROM
                 NEW.source_product_runtime_execution_id OR
               decision_row.merged_target_artifact_id IS DISTINCT FROM
                 NEW.source_merged_target_artifact_id THEN
              RAISE EXCEPTION 'OOS Recommendation source Decision identity drifted';
            END IF;
          END IF;
          IF NEW.recommendation_document->>'recommendation_fingerprint' IS DISTINCT FROM
               NEW.recommendation_fingerprint OR
             NEW.recommendation_document->>'source_kind' IS DISTINCT FROM NEW.source_kind OR
             NEW.recommendation_document->>'decision_session' IS DISTINCT FROM
               NEW.decision_session::text OR
             (NEW.recommendation_document->>'not_oos')::boolean IS DISTINCT FROM
               (NOT NEW.oos_eligible) THEN
            RAISE EXCEPTION 'Recommendation document identity is invalid';
          END IF;
          RETURN NEW;
        END $$;

        CREATE FUNCTION product.validate_v023_product_recommendation_member()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE artifact_status varchar; profile_row record;
        BEGIN
          SELECT artifact.status INTO artifact_status
            FROM product.v023_product_recommendation recommendation
            JOIN lineage.artifact artifact ON artifact.artifact_id=recommendation.artifact_id
           WHERE recommendation.product_recommendation_id=NEW.product_recommendation_id;
          IF artifact_status IS DISTINCT FROM 'draft' THEN
            RAISE EXCEPTION 'Recommendation members require a draft parent Artifact';
          END IF;
          IF NEW.security_id IS NOT NULL THEN
            SELECT profile.security_id,profile.asset_registry_release_id
              INTO profile_row FROM catalog.security_profile profile
             WHERE profile.security_profile_id=NEW.security_profile_id;
            IF profile_row.security_id IS DISTINCT FROM NEW.security_id OR
               profile_row.asset_registry_release_id IS DISTINCT FROM
                 NEW.asset_registry_release_id THEN
              RAISE EXCEPTION 'Recommendation member profile identity drifted';
            END IF;
          END IF;
          RETURN NEW;
        END $$;

        CREATE FUNCTION product.validate_v023_product_recommendation_complete()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE actual_count integer; selected_count integer;
        BEGIN
          SELECT count(*),count(*) FILTER (
                   WHERE member_role='risk' AND selected
                 ) INTO actual_count,selected_count
            FROM product.v023_product_recommendation_member member
           WHERE member.product_recommendation_id=NEW.product_recommendation_id;
          IF actual_count<>NEW.member_count OR selected_count<>NEW.selected_risk_count THEN
            RAISE EXCEPTION 'Recommendation member set is incomplete';
          END IF;
          RETURN NEW;
        END $$;

        CREATE FUNCTION product.validate_v023_recommendation_head_activation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE recommendation_enrollment uuid; recommendation_status varchar;
                current_row record;
        BEGIN
          SELECT recommendation.product_enrollment_id,artifact.status
            INTO recommendation_enrollment,recommendation_status
            FROM product.v023_product_recommendation recommendation
            JOIN lineage.artifact artifact ON artifact.artifact_id=recommendation.artifact_id
           WHERE recommendation.product_recommendation_id=NEW.product_recommendation_id;
          SELECT activation.product_recommendation_id,activation.sequence_number
            INTO current_row
            FROM product.v023_recommendation_head_activation activation
           WHERE activation.product_enrollment_id=NEW.product_enrollment_id
           ORDER BY activation.sequence_number DESC LIMIT 1 FOR UPDATE;
          IF recommendation_enrollment IS DISTINCT FROM NEW.product_enrollment_id OR
             recommendation_status IS DISTINCT FROM 'published' OR
             NEW.sequence_number IS DISTINCT FROM COALESCE(current_row.sequence_number,0)+1 OR
             NEW.previous_product_recommendation_id IS DISTINCT FROM
               current_row.product_recommendation_id THEN
            RAISE EXCEPTION 'Recommendation Head activation failed compare-and-swap';
          END IF;
          RETURN NEW;
        END $$;

        CREATE FUNCTION product.reject_v023_recommendation_ledger_delete()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'Recommendation work ledger records cannot be deleted';
        END $$;

        CREATE TRIGGER trg_v023_product_recommendation_validate
          BEFORE INSERT ON product.v023_product_recommendation
          FOR EACH ROW EXECUTE FUNCTION product.validate_v023_product_recommendation();
        CREATE TRIGGER trg_v023_product_recommendation_member_validate
          BEFORE INSERT ON product.v023_product_recommendation_member
          FOR EACH ROW EXECUTE FUNCTION product.validate_v023_product_recommendation_member();
        CREATE CONSTRAINT TRIGGER trg_v023_product_recommendation_complete
          AFTER INSERT ON product.v023_product_recommendation
          DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
          EXECUTE FUNCTION product.validate_v023_product_recommendation_complete();
        CREATE TRIGGER trg_v023_product_recommendation_immutable
          BEFORE UPDATE OR DELETE ON product.v023_product_recommendation
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        CREATE TRIGGER trg_v023_product_recommendation_member_immutable
          BEFORE UPDATE OR DELETE ON product.v023_product_recommendation_member
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        CREATE TRIGGER trg_v023_recommendation_head_activation_validate
          BEFORE INSERT ON product.v023_recommendation_head_activation
          FOR EACH ROW EXECUTE FUNCTION product.validate_v023_recommendation_head_activation();
        CREATE TRIGGER trg_v023_recommendation_head_activation_immutable
          BEFORE UPDATE OR DELETE ON product.v023_recommendation_head_activation
          FOR EACH ROW EXECUTE FUNCTION lineage.reject_record_mutation();
        CREATE TRIGGER trg_v023_recommendation_work_no_delete
          BEFORE DELETE ON product.v023_recommendation_work_item
          FOR EACH ROW EXECUTE FUNCTION product.reject_v023_recommendation_ledger_delete();
        CREATE TRIGGER trg_v023_recommendation_attempt_no_delete
          BEFORE DELETE ON product.v023_recommendation_attempt
          FOR EACH ROW EXECUTE FUNCTION product.reject_v023_recommendation_ledger_delete();
        """
    )


def downgrade() -> None:
    _replace_product_input_validator_fragment(
        "(session_row.ordinal<first_row.ordinal AND NOT EXISTS (\n"
        "               SELECT 1 FROM product.v023_recommendation_work_item bootstrap\n"
        "                WHERE bootstrap.product_enrollment_id=NEW.product_enrollment_id\n"
        "                  AND bootstrap.cadence_session=session_row.session_date\n"
        "                  AND bootstrap.source_kind='bootstrap_research'\n"
        "                  AND bootstrap.status IN ('pending','running')\n"
        "             )) OR",
        "session_row.ordinal<first_row.ordinal OR",
    )
    op.execute(
        """
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM product.v023_product_recommendation) OR
             EXISTS (SELECT 1 FROM product.v023_recommendation_work_item) THEN
            RAISE EXCEPTION 'Cannot downgrade durable Product Recommendation state';
          END IF;
        END $$;
        DROP VIEW product.v023_current_recommendation_head;
        DROP FUNCTION IF EXISTS product.reject_v023_recommendation_ledger_delete() CASCADE;
        DROP FUNCTION IF EXISTS product.validate_v023_recommendation_head_activation() CASCADE;
        DROP FUNCTION IF EXISTS product.validate_v023_product_recommendation_complete() CASCADE;
        DROP FUNCTION IF EXISTS product.validate_v023_product_recommendation_member() CASCADE;
        DROP FUNCTION IF EXISTS product.validate_v023_product_recommendation() CASCADE;
        DROP TABLE product.v023_recommendation_attempt;
        DROP TABLE product.v023_recommendation_work_item;
        DROP TABLE product.v023_recommendation_head_activation;
        DROP TABLE product.v023_product_recommendation_member;
        DROP TABLE product.v023_product_recommendation;
        """
    )
