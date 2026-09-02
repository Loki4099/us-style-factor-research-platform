# ruff: noqa: E501
"""Bind supervised Product aggregation to its exact active model state.

Revision ID: 20260831_198_prod_super_stage
Revises: 20260831_197_product_current_bar
"""

from __future__ import annotations

from alembic import op

revision = "20260831_198_prod_super_stage"
down_revision = "20260831_197_product_current_bar"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(_validation_function(supervised_model_state=True))


def downgrade() -> None:
    op.execute(_validation_function(supervised_model_state=False))


def _validation_function(*, supervised_model_state: bool) -> str:
    mode_declaration = (
        "execution_mode varchar; execution_version uuid;"
        if supervised_model_state
        else ""
    )
    mode_query = (
        """
          SELECT aggregation_version.execution_mode,snapshot.execution_version_id
            INTO execution_mode,execution_version
            FROM product.v022_product_runtime_execution execution
            JOIN product.v022_product_input_snapshot snapshot
              ON snapshot.product_input_snapshot_id=
                 execution.product_input_snapshot_id
            JOIN experiment.v022_research_configuration_snapshot configuration
              ON configuration.configuration_snapshot_id=
                 execution.configuration_snapshot_id
            JOIN strategy.v022_compiled_strategy_branch branch
              ON branch.compiled_strategy_branch_id=
                 configuration.compiled_strategy_branch_id
            JOIN workspace.compiled_aggregation_instance instance
              ON instance.compiled_aggregation_instance_id=
                 branch.compiled_aggregation_instance_id
            JOIN aggregation.aggregation_version aggregation_version
              ON aggregation_version.aggregation_version_id=
                 instance.aggregation_version_id
           WHERE execution.product_runtime_execution_id=
                 NEW.product_runtime_execution_id;
        """
        if supervised_model_state
        else ""
    )
    aggregation_topology = (
        """
            topology_valid := topology_valid AND NEW.input_count>=2 AND (
              (execution_mode='deterministic' AND NOT EXISTS (
                SELECT 1 FROM product.v022_product_runtime_stage_input input
                 WHERE input.product_runtime_stage_id=NEW.product_runtime_stage_id
                   AND input.ordinal>0 AND input.role<>'processing_manifest'
              )) OR
              (execution_mode='supervised' AND NEW.input_count>=3 AND
               EXISTS (
                 SELECT 1
                   FROM product.v022_product_runtime_stage_input input
                   JOIN product.v022_product_ensemble_state state
                     ON state.artifact_id=input.input_artifact_id
                    AND state.execution_version_id=execution_version
                  WHERE input.product_runtime_stage_id=
                        NEW.product_runtime_stage_id
                    AND input.ordinal=NEW.input_count-1
                    AND input.role='active_model_state'
               ) AND NOT EXISTS (
                 SELECT 1 FROM product.v022_product_runtime_stage_input input
                  WHERE input.product_runtime_stage_id=
                        NEW.product_runtime_stage_id
                    AND input.ordinal>0
                    AND (
                      (input.ordinal<NEW.input_count-1 AND
                       input.role<>'processing_manifest') OR
                      (input.ordinal=NEW.input_count-1 AND
                       input.role<>'active_model_state')
                    )
               ))
            );
        """
        if supervised_model_state
        else """
            topology_valid := topology_valid AND NEW.input_count>=2 AND NOT EXISTS (
              SELECT 1 FROM product.v022_product_runtime_stage_input input
               WHERE input.product_runtime_stage_id=NEW.product_runtime_stage_id
                 AND input.ordinal>0 AND input.role<>'processing_manifest'
            );
        """
    )
    return f"""
        CREATE OR REPLACE FUNCTION product.validate_v022_product_runtime_stage_complete()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE execution_artifact uuid; actual_count integer;
                minimum_ordinal integer; maximum_ordinal integer;
                input_lineage_matches boolean; topology_valid boolean;
                {mode_declaration}
        BEGIN
          SELECT artifact_id INTO execution_artifact
            FROM product.v022_product_runtime_execution
           WHERE product_runtime_execution_id=NEW.product_runtime_execution_id;
          {mode_query}
          SELECT count(*),min(ordinal),max(ordinal),
                 coalesce(bool_and(EXISTS (
                   SELECT 1 FROM lineage.artifact_dependency dependency
                    WHERE dependency.artifact_id=NEW.artifact_id
                      AND dependency.depends_on_artifact_id=input.input_artifact_id
                      AND dependency.role=input.role
                      AND dependency.ordinal=input.ordinal
                 )),false)
            INTO actual_count,minimum_ordinal,maximum_ordinal,input_lineage_matches
            FROM product.v022_product_runtime_stage_input input
           WHERE input.product_runtime_stage_id=NEW.product_runtime_stage_id;
          topology_valid := EXISTS (
            SELECT 1 FROM product.v022_product_runtime_stage_input root
             WHERE root.product_runtime_stage_id=NEW.product_runtime_stage_id
               AND root.ordinal=0 AND root.role='runtime_execution'
               AND root.input_artifact_id=execution_artifact
          );
          IF NEW.stage_kind='aggregation' THEN
            {aggregation_topology}
          ELSIF NEW.stage_kind='strategy' THEN
            topology_valid := topology_valid AND NEW.input_count=2 AND EXISTS (
              SELECT 1 FROM product.v022_product_runtime_stage_input input
              JOIN product.v022_product_runtime_stage prior
                ON prior.artifact_id=input.input_artifact_id
               AND prior.product_runtime_execution_id=NEW.product_runtime_execution_id
               AND prior.stage_kind='aggregation'
             WHERE input.product_runtime_stage_id=NEW.product_runtime_stage_id
               AND input.ordinal=1 AND input.role='aggregation_output'
            );
          ELSIF NEW.stage_kind='defense' THEN
            topology_valid := topology_valid AND NEW.input_count=1;
          ELSIF NEW.stage_kind='merge' THEN
            topology_valid := topology_valid AND NEW.input_count IN (2,3) AND EXISTS (
              SELECT 1 FROM product.v022_product_runtime_stage_input input
              JOIN product.v022_product_runtime_stage prior
                ON prior.artifact_id=input.input_artifact_id
               AND prior.product_runtime_execution_id=NEW.product_runtime_execution_id
               AND prior.stage_kind='strategy'
             WHERE input.product_runtime_stage_id=NEW.product_runtime_stage_id
               AND input.ordinal=1 AND input.role='strategy_target'
            ) AND (
              (NEW.input_count=2 AND NOT EXISTS (
                SELECT 1 FROM product.v022_product_runtime_stage_input input
                 WHERE input.product_runtime_stage_id=NEW.product_runtime_stage_id
                   AND input.role='defense_decision'
              )) OR
              (NEW.input_count=3 AND EXISTS (
                SELECT 1 FROM product.v022_product_runtime_stage_input input
                JOIN product.v022_product_runtime_stage prior
                  ON prior.artifact_id=input.input_artifact_id
                 AND prior.product_runtime_execution_id=NEW.product_runtime_execution_id
                 AND prior.stage_kind='defense'
               WHERE input.product_runtime_stage_id=NEW.product_runtime_stage_id
                 AND input.ordinal=2 AND input.role='defense_decision'
              ))
            );
          END IF;
          IF actual_count<>NEW.input_count OR minimum_ordinal<>0 OR
             maximum_ordinal<>NEW.input_count-1 OR NOT input_lineage_matches OR
             (SELECT count(*) FROM lineage.artifact_dependency dependency
               WHERE dependency.artifact_id=NEW.artifact_id)<>NEW.input_count OR
             NOT topology_valid THEN
            RAISE EXCEPTION 'Product Runtime Stage exact input closure invalid';
          END IF;
          RETURN NEW;
        END $$;
    """
