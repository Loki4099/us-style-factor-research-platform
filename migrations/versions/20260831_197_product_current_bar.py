"""Require an exact decision-session bar for executable Product members.

Revision ID: 20260831_197_product_current_bar
Revises: 20260831_196_purge_cache_guard
"""

from alembic import op

revision = "20260831_197_product_current_bar"
down_revision = "20260831_196_purge_cache_guard"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(_validation_function(require_current_bar=True))


def downgrade() -> None:
    op.execute(_validation_function(require_current_bar=False))


def _validation_function(*, require_current_bar: bool) -> str:
    current_declaration = "expected_current boolean;" if require_current_bar else ""
    current_query = (
        """
          SELECT EXISTS (
            SELECT 1 FROM data.daily_bar direct
             WHERE direct.dataset_publication_id=input_row.dataset_publication_id
               AND direct.asset_id=expected_member.legacy_asset_id
               AND direct.session_date=input_row.input_end
            UNION ALL
            SELECT 1 FROM data.v023_dataset_overlay_binding binding
            JOIN data.daily_bar base
              ON base.dataset_publication_id=binding.base_dataset_publication_id
             AND base.asset_id=expected_member.legacy_asset_id
             AND base.session_date=input_row.input_end
             WHERE binding.overlay_dataset_publication_id=
                   input_row.dataset_publication_id
          ) INTO expected_current;
        """
        if require_current_bar
        else ""
    )
    observed_query = (
        """
          SELECT count(DISTINCT observed.session_date) INTO expected_observed
            FROM (
              SELECT direct.session_date FROM data.daily_bar direct
               WHERE direct.dataset_publication_id=input_row.dataset_publication_id
                 AND direct.asset_id=expected_member.legacy_asset_id
                 AND direct.session_date BETWEEN input_row.input_start AND input_row.input_end
              UNION ALL
              SELECT base.session_date
                FROM data.v023_dataset_overlay_binding binding
                JOIN data.daily_bar base
                  ON base.dataset_publication_id=binding.base_dataset_publication_id
                 AND base.asset_id=expected_member.legacy_asset_id
                 AND base.session_date BETWEEN input_row.input_start AND input_row.input_end
               WHERE binding.overlay_dataset_publication_id=
                     input_row.dataset_publication_id
            ) observed;
        """
        if require_current_bar
        else """
          SELECT count(DISTINCT bar.session_date) INTO expected_observed
            FROM data.daily_bar bar
           WHERE bar.dataset_publication_id=input_row.dataset_publication_id
             AND bar.asset_id=expected_member.legacy_asset_id
             AND bar.session_date BETWEEN input_row.input_start AND input_row.input_end;
        """
    )
    current_guard = (
        """
             (NEW.member_document->>'has_current_bar')::boolean IS DISTINCT FROM
               expected_current OR
             NEW.is_selectable IS DISTINCT FROM
               (expected_observed>=504 AND expected_current AND
                NOT expected_excluded AND NOT expected_terminal) OR
        """
        if require_current_bar
        else """
             NEW.is_selectable IS DISTINCT FROM
               (expected_observed>=504 AND NOT expected_excluded AND NOT expected_terminal) OR
        """
    )
    return f"""
        CREATE OR REPLACE FUNCTION product.validate_v022_product_input_member()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE input_row record; expected_snapshot_id uuid; expected_member record;
                expected_observed integer; expected_excluded boolean;
                expected_terminal boolean; {current_declaration}
        BEGIN
          SELECT input.*,artifact.status INTO input_row
            FROM product.v022_product_input_snapshot input
            JOIN lineage.artifact artifact ON artifact.artifact_id=input.artifact_id
           WHERE input.product_input_snapshot_id=NEW.product_input_snapshot_id;
          SELECT snapshot.universe_snapshot_id INTO expected_snapshot_id
            FROM catalog.universe_snapshot snapshot
           WHERE snapshot.universe_history_id=input_row.universe_history_id
             AND snapshot.effective_session<=input_row.input_end
           ORDER BY snapshot.effective_session DESC,snapshot.universe_snapshot_id DESC
           LIMIT 1;
          SELECT member.ordinal,security.legacy_asset_id,security.security_key
            INTO expected_member
            FROM catalog.universe_snapshot_member member
            JOIN catalog.security security ON security.security_id=member.security_id
           WHERE member.universe_snapshot_id=expected_snapshot_id
             AND member.security_id=NEW.security_id;
          {observed_query}
          {current_query}
          SELECT EXISTS (
            SELECT 1 FROM data.v022_dataset_gate_uniform_exclusion exclusion
             WHERE exclusion.dataset_gate_assessment_id=
                   input_row.dataset_gate_assessment_id
               AND exclusion.security_id=NEW.security_id
               AND exclusion.exclusion_start<=input_row.input_end
               AND exclusion.exclusion_end>=input_row.input_end
          ) INTO expected_excluded;
          SELECT EXISTS (
            SELECT 1 FROM catalog.security_terminal_event terminal
             WHERE terminal.security_id=NEW.security_id
               AND terminal.effective_session<=input_row.input_end
               AND terminal.status='confirmed'
          ) INTO expected_terminal;
          IF input_row.status IS DISTINCT FROM 'draft' OR
             expected_snapshot_id IS NULL OR
             NEW.universe_snapshot_id IS DISTINCT FROM expected_snapshot_id OR
             expected_member.ordinal IS DISTINCT FROM NEW.ordinal OR
             expected_member.legacy_asset_id IS DISTINCT FROM NEW.legacy_asset_id OR
             expected_member.security_key IS DISTINCT FROM NEW.asset_key OR
             expected_observed IS DISTINCT FROM NEW.observed_session_count OR
             expected_excluded IS DISTINCT FROM NEW.is_uniformly_excluded OR
             expected_terminal IS DISTINCT FROM NEW.is_terminal OR
             NEW.required_history_sessions<>504 OR
             NEW.is_warmup_ready IS DISTINCT FROM (expected_observed>=504) OR
             {current_guard}
             false THEN
            RAISE EXCEPTION
              'Product Input member does not match its exact decision-session universe';
          END IF;
          RETURN NEW;
        END $$
    """
