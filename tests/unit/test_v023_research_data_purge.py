from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from style_rotation.runtime.research_data_purge import ResearchDataPurgeService


@dataclass
class _Result:
    rowcount: int


class _Connection:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def execute(self, statement: Any, parameters: dict[str, Any]) -> _Result:
        self.calls.append((str(statement), parameters))
        return _Result(3)


def test_allow_and_delete_registers_exact_row_preimages_before_delete() -> None:
    connection = _Connection()

    deleted = ResearchDataPurgeService._allow_and_delete(  # type: ignore[arg-type]
        connection,
        "experiment.v022_research_suite",
        "target.research_suite_id=:suite",
        {"suite": "suite-1"},
    )

    assert deleted == 3
    assert len(connection.calls) == 2
    allow_sql, allow_parameters = connection.calls[0]
    delete_sql, delete_parameters = connection.calls[1]
    assert "to_jsonb(target)" in allow_sql
    assert "md5(to_jsonb(target)::text)" in allow_sql
    assert "pg_temp.research_purge_row_allowlist" in allow_sql
    assert allow_parameters == {
        "suite": "suite-1",
        "_schema": "experiment",
        "_table": "v022_research_suite",
    }
    assert delete_sql.startswith("DELETE FROM experiment.v022_research_suite")
    assert delete_parameters == {"suite": "suite-1"}


def test_graph_run_selector_includes_obsolete_suite_and_unreferenced_terminal_runs() -> None:
    sql = ResearchDataPurgeService.PURGE_GRAPH_RUN_SELECTION_SQL

    assert "FROM experiment.v022_research_suite_graph_run_binding old_binding" in sql
    assert "JOIN purge_suite old_suite" in sql
    assert "old_suite.research_suite_id=old_binding.research_suite_id" in sql
    assert "UNION SELECT run.graph_run_id FROM workspace.v022_graph_run run" in sql
    assert "run.status IN ('completed','failed','cancelled','invalidated')" in sql
    for reference in (
        "aggregation.graph_run_aggregation_binding",
        "defense.v022_defense_run",
        "experiment.v022_research_suite_graph_run_binding",
        "experiment.v022_suite_runtime_plan",
        "processing.graph_run_node_binding",
        "processing.layer_export_request",
        "strategy.v022_sleeve_merge_runtime",
        "strategy.v022_strategy_target_runtime",
        "workspace.v022_graph_work_consumer",
    ):
        assert reference in sql


def test_graph_run_selector_protects_runs_shared_with_surviving_suites() -> None:
    sql = ResearchDataPurgeService.PURGE_GRAPH_RUN_SELECTION_SQL

    assert "keep_binding.graph_run_id=old_binding.graph_run_id" in sql
    assert "candidate.research_suite_id=keep_binding.research_suite_id" in sql


def test_purge_closes_terminal_orphan_work_and_materialization_history() -> None:
    source = __import__("inspect").getsource(ResearchDataPurgeService.execute)

    assert "'reused','blocked_upstream_failed'" in source
    assert "purge_signal_materialization_binding" in source
    assert "purge_factor_materialization_binding" in source
    assert "experiment.v023_suite_materialization_binding" in source
    assert "FROM experiment.v022_research_suite suite" in source
    assert "live_orphan_suite_graph_lease" in __import__("inspect").getsource(
        ResearchDataPurgeService.inspect
    )
    assert source.index('"experiment.v023_suite_materialization_binding"') < source.index(
        '"workspace.v023_graph_signal_materialization_binding"'
    )
    assert source.index('"workspace.v023_graph_signal_materialization_binding"') < source.index(
        '"workspace.v023_graph_factor_materialization_binding"'
    )
