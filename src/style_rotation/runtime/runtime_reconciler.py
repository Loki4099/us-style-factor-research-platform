from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, text


@dataclass(frozen=True, slots=True)
class RuntimeReconciliationInspection:
    active_ownerless_runs: int
    terminal_ownerless_runs: int
    active_consumerless_work: int
    expired_active_leases: int
    terminal_work_active_aggregation: int
    terminal_work_active_node: int
    completed_child_active_work: int

    @property
    def healthy(self) -> bool:
        return not any(
            (
                self.active_ownerless_runs,
                self.terminal_ownerless_runs,
                self.active_consumerless_work,
                self.expired_active_leases,
                self.terminal_work_active_aggregation,
                self.terminal_work_active_node,
                self.completed_child_active_work,
            )
        )

    def to_dict(self) -> dict[str, int | bool]:
        return {
            "active_ownerless_runs": self.active_ownerless_runs,
            "terminal_ownerless_runs": self.terminal_ownerless_runs,
            "active_consumerless_work": self.active_consumerless_work,
            "expired_active_leases": self.expired_active_leases,
            "terminal_work_active_aggregation": self.terminal_work_active_aggregation,
            "terminal_work_active_node": self.terminal_work_active_node,
            "completed_child_active_work": self.completed_child_active_work,
            "healthy": self.healthy,
        }


class RuntimeReconciler:
    """Converge Graph/Work/child state using published evidence, never guesses."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def inspect(self) -> RuntimeReconciliationInspection:
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT
                      (SELECT count(*) FROM workspace.v022_graph_run run
                        WHERE run.status IN ('planning','ready','running')
                          AND NOT EXISTS (
                            SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                             WHERE consumer.graph_run_id=run.graph_run_id
                               AND consumer.released_at IS NULL)) AS ownerless_runs,
                      (SELECT count(*) FROM workspace.v022_graph_run run
                        WHERE run.status IN ('completed','failed','cancelled','invalidated')
                          AND NOT EXISTS (
                            SELECT 1 FROM aggregation.graph_run_aggregation_binding ref
                             WHERE ref.graph_run_id=run.graph_run_id)
                          AND NOT EXISTS (
                            SELECT 1 FROM defense.v022_defense_run ref
                             WHERE ref.graph_run_id=run.graph_run_id)
                          AND NOT EXISTS (
                            SELECT 1
                              FROM experiment.v022_research_suite_graph_run_binding ref
                             WHERE ref.graph_run_id=run.graph_run_id)
                          AND NOT EXISTS (
                            SELECT 1 FROM experiment.v022_suite_runtime_plan ref
                             WHERE ref.graph_run_id=run.graph_run_id)
                          AND NOT EXISTS (
                            SELECT 1 FROM processing.graph_run_node_binding ref
                             WHERE ref.graph_run_id=run.graph_run_id)
                          AND NOT EXISTS (
                            SELECT 1 FROM processing.layer_export_request ref
                             WHERE ref.graph_run_id=run.graph_run_id)
                          AND NOT EXISTS (
                            SELECT 1 FROM strategy.v022_sleeve_merge_runtime ref
                             WHERE ref.graph_run_id=run.graph_run_id)
                          AND NOT EXISTS (
                            SELECT 1 FROM strategy.v022_strategy_target_runtime ref
                             WHERE ref.graph_run_id=run.graph_run_id)
                          AND NOT EXISTS (
                            SELECT 1 FROM workspace.v022_graph_work_consumer ref
                             WHERE ref.graph_run_id=run.graph_run_id))
                        AS terminal_ownerless_runs,
                      (SELECT count(*) FROM workspace.v022_graph_work_item work
                        WHERE work.status IN ('queued','running')
                          AND NOT EXISTS (
                            SELECT 1 FROM workspace.v022_graph_work_consumer consumer
                             WHERE consumer.graph_work_item_id=work.graph_work_item_id
                               AND consumer.released_at IS NULL)) AS consumerless_work,
                      (SELECT count(*) FROM workspace.v022_graph_work_item work
                        WHERE work.status='running' AND work.lease_expires_at<now())
                        AS expired_leases,
                      (SELECT count(*)
                         FROM aggregation.graph_run_aggregation_binding binding
                         JOIN aggregation.aggregation_run run
                           ON run.aggregation_run_id=binding.aggregation_run_id
                         JOIN workspace.v022_graph_work_item work
                           ON work.graph_work_item_id=binding.graph_work_item_id
                        WHERE work.status NOT IN ('queued','running')
                          AND run.status IN ('queued','running')) AS split_aggregation,
                      (SELECT count(*)
                         FROM processing.graph_run_node_binding binding
                         JOIN processing.node_run run ON run.node_run_id=binding.node_run_id
                         JOIN workspace.v022_graph_work_item work
                           ON work.graph_work_item_id=binding.graph_work_item_id
                        WHERE work.status NOT IN ('queued','running')
                          AND run.status='running') AS split_node,
                      (SELECT count(*) FROM workspace.v022_graph_work_item work
                        WHERE work.status='running' AND work.lease_expires_at<now()
                          AND (EXISTS (
                            SELECT 1 FROM aggregation.graph_run_aggregation_binding binding
                            JOIN aggregation.aggregation_run run
                              ON run.aggregation_run_id=binding.aggregation_run_id
                           WHERE binding.graph_work_item_id=work.graph_work_item_id
                             AND run.status='completed') OR EXISTS (
                            SELECT 1 FROM processing.graph_run_node_binding binding
                            JOIN processing.node_run run ON run.node_run_id=binding.node_run_id
                           WHERE binding.graph_work_item_id=work.graph_work_item_id
                             AND run.status='completed'))) AS completed_child_active_work
                    """
                )
            ).mappings().one()
        return RuntimeReconciliationInspection(
            active_ownerless_runs=int(row["ownerless_runs"]),
            terminal_ownerless_runs=int(row["terminal_ownerless_runs"]),
            active_consumerless_work=int(row["consumerless_work"]),
            expired_active_leases=int(row["expired_leases"]),
            terminal_work_active_aggregation=int(row["split_aggregation"]),
            terminal_work_active_node=int(row["split_node"]),
            completed_child_active_work=int(row["completed_child_active_work"]),
        )

    def reconcile(self) -> dict[str, Any]:
        with self._engine.begin() as connection:
            result = connection.scalar(
                text("SELECT workspace.v023_reconcile_graph_runtime()")
            )
        return dict(result or {})

    def reconcile_and_verify(self) -> dict[str, Any]:
        outcome = self.reconcile()
        inspection = self.inspect()
        if not inspection.healthy:
            raise RuntimeError(
                "runtime_reconciliation_incomplete:" + str(inspection.to_dict())
            )
        return {"outcome": outcome, "inspection": inspection.to_dict()}
