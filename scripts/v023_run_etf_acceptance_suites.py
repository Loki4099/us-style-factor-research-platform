from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, text

from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.runtime.draft_service import GraphDraftService, GraphDraftSnapshot
from style_rotation.runtime.suite_launch_batch import (
    SuiteLaunchBatchRequest,
    SuiteLaunchBatchService,
)
from style_rotation.runtime.suite_runtime_commands import SuiteRuntimeCommandService
from style_rotation.runtime.suite_runtime_worker import SuiteRuntimeWorker
from style_rotation.runtime.workspace_view import representative_workspace_service

ACTOR = "codex-v023-etf-acceptance"
REGISTRY_VERSION = "0.23.4"
SMOKE_VERSION = 19


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Launch and finish the frozen v0.23 ETF weekly/monthly acceptance Suites"
    )
    parser.add_argument("--payload-directory", type=Path, required=True)
    parser.add_argument("--max-worker-cycles", type=int, default=100)
    args = parser.parse_args()
    if args.max_worker_cycles < 1:
        raise ValueError("max worker cycles must be positive")
    engine = create_postgres_engine(get_settings().database_url)
    try:
        draft_service = GraphDraftService(engine, representative_workspace_service())
        draft = draft_service.create(
            researcher_key=ACTOR,
            draft_key=f"etf_v023_formal_20_acceptance_v{SMOKE_VERSION}",
            name="v0.23 formal 20-ETF acceptance",
            idempotency_key=_stable("create"),
            frequency="weekly",
        )
        if draft.status == "draft":
            compiled = draft_service.current_compile(
                draft.graph_draft_id, actor_key=ACTOR
            )
            if compiled is None:
                if draft.revision <= 1:
                    draft = _configure(engine, draft_service, draft)
                compiled = draft_service.compile(
                    draft.graph_draft_id,
                    expected_revision=draft.revision,
                    actor_key=ACTOR,
                    idempotency_key=_stable("compile"),
                )
        else:
            compiled = draft_service.current_compile(
                draft.graph_draft_id, actor_key=ACTOR
            )
            if compiled is None:
                raise RuntimeError("Locked ETF acceptance Draft has no compile")
        commands = SuiteRuntimeCommandService(engine)
        batch_service = SuiteLaunchBatchService(
            engine, graph_drafts=draft_service, graph_suites=commands
        )
        batch = batch_service.submit(
            SuiteLaunchBatchRequest(
                actor_key=ACTOR,
                idempotency_key=_stable("launch"),
                source_graph_draft_id=draft.graph_draft_id,
                source_graph_draft_revision=draft.revision,
                source_compiled_research_graph_id=compiled.compiled_research_graph_id,
                frequencies=("weekly", "monthly"),
                suite_mode="exploratory",
            )
        )
        suite_ids = tuple(
            uuid.UUID(str(item["research_suite_id"])) for item in batch["children"]
        )
        worker = SuiteRuntimeWorker(
            engine,
            payload_directory=args.payload_directory,
            worker_key=ACTOR,
        )
        outcomes: list[dict[str, Any]] = []
        for _ in range(args.max_worker_cycles):
            statuses = _terminal_statuses(engine, suite_ids)
            if all(item["terminal"] for item in statuses):
                break
            outcome = worker.run_once(research_suite_ids=suite_ids)
            outcomes.append(
                {
                    "status": outcome.status,
                    "research_suite_id": str(outcome.research_suite_id),
                    "graph_run_id": str(outcome.graph_run_id),
                    "graph_work_item_id": str(outcome.graph_work_item_id),
                }
            )
            if outcome.status == "idle":
                raise RuntimeError("ETF acceptance worker became idle before terminal state")
        statuses = _terminal_statuses(engine, suite_ids)
        if not all(item["terminal"] for item in statuses):
            raise RuntimeError("ETF acceptance Suites did not reach terminal state")
        print(
            json.dumps(
                {
                    "batch": batch_service.status(
                        uuid.UUID(str(batch["suite_launch_batch_id"]))
                    ),
                    "compiled_research_graph_id": str(
                        compiled.compiled_research_graph_id
                    ),
                    "worker_outcomes": outcomes,
                    "terminal_suites": statuses,
                },
                default=str,
                indent=2,
                sort_keys=True,
            )
        )
        incomplete = [
            item
            for item in statuses
            if item["graph_run_status"] != "completed" or item["result_count"] < 1
        ]
        if incomplete:
            raise RuntimeError(
                "ETF acceptance requires completed Graph Runs with published Portfolio results"
            )
    finally:
        engine.dispose()
    return 0


def _configure(
    engine: Engine,
    drafts: GraphDraftService,
    draft: GraphDraftSnapshot,
) -> GraphDraftSnapshot:
    with engine.connect() as connection:
        security_ids = tuple(
            connection.scalars(
                text(
                    """
                    SELECT profile.security_id
                      FROM catalog.asset_registry_release release
                      JOIN lineage.artifact_dependency gate_dependency
                        ON gate_dependency.artifact_id=release.artifact_id
                       AND gate_dependency.role='dataset_gate_assessment'
                      JOIN data.v022_dataset_gate_assessment gate
                        ON gate.artifact_id=gate_dependency.depends_on_artifact_id
                      JOIN catalog.universe_snapshot snapshot
                        ON snapshot.universe_history_id=gate.universe_history_id
                       AND snapshot.effective_session=(
                           SELECT max(inner_snapshot.effective_session)
                             FROM catalog.universe_snapshot inner_snapshot
                            WHERE inner_snapshot.universe_history_id=
                                  gate.universe_history_id
                       )
                      JOIN catalog.universe_snapshot_member member
                        ON member.universe_snapshot_id=snapshot.universe_snapshot_id
                      JOIN catalog.security_profile profile
                        ON profile.asset_registry_release_id=
                           release.asset_registry_release_id
                       AND profile.security_id=member.security_id
                     WHERE release.catalog_version=:catalog_version
                     ORDER BY member.ordinal
                    """
                ),
                {"catalog_version": REGISTRY_VERSION},
            ).all()
        )
    if len(security_ids) != 20:
        raise ValueError("ETF acceptance requires exactly 20 formal eligible Securities")
    events: tuple[tuple[str, dict[str, Any]], ...] = (
        ("set_asset_selection", {"security_ids": [str(item) for item in security_ids]}),
        (
            "batch_select_feature_occurrences",
            {
                "occurrences": [
                    {"feature_key": "return_continuation__w5", "stage_no": 3},
                    {"feature_key": "return_continuation__w20", "stage_no": 3},
                    {"feature_key": "return_continuation__w60", "stage_no": 3},
                    {"feature_key": "return_continuation__w252", "stage_no": 3},
                ]
            },
        ),
        ("select_aggregation_family", {"family_key": "flat_equal_weight_mean"}),
        (
            "set_aggregation_parameter_presets",
            {
                "family_key": "flat_equal_weight_mean",
                "preset_keys": ["signal_equal_v1"],
            },
        ),
        (
            "set_strategy_parameter_presets",
            {
                "strategy_key": "cross_section_rank_top_k_parity",
                "preset_keys": ["k2"],
            },
        ),
        ("select_defense", {"defense_key": "none"}),
    )
    current = draft
    for ordinal, (event_type, event) in enumerate(events):
        current = drafts.apply_event(
            current.graph_draft_id,
            expected_revision=current.revision,
            actor_key=ACTOR,
            idempotency_key=_stable(f"event:{ordinal}:{event_type}"),
            event_type=event_type,
            event=event,
        ).snapshot
    return current


def _terminal_statuses(
    engine: Engine, suite_ids: tuple[uuid.UUID, ...]
) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                """
                SELECT suite.research_suite_id,graph.frequency,run.graph_run_id,
                       run.status AS graph_run_status,
                       count(result.portfolio_cell_runtime_result_id) AS result_count,
                       array_remove(array_agg(DISTINCT result.artifact_id),NULL) AS result_ids
                  FROM experiment.v022_research_suite suite
                  JOIN workspace.compiled_research_graph graph
                    ON graph.compiled_research_graph_id=suite.compiled_research_graph_id
                  LEFT JOIN experiment.v022_research_suite_graph_run_binding binding
                    ON binding.research_suite_id=suite.research_suite_id
                  LEFT JOIN workspace.v022_graph_run run
                    ON run.graph_run_id=binding.graph_run_id
                  LEFT JOIN experiment.v022_suite_runtime_plan plan
                    ON plan.graph_run_id=run.graph_run_id
                  LEFT JOIN experiment.v022_portfolio_cell_work_spec spec
                    ON spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                  LEFT JOIN experiment.v022_portfolio_cell_runtime_result result
                    ON result.graph_work_item_id=spec.graph_work_item_id
                 WHERE suite.research_suite_id=ANY(:suite_ids)
                 GROUP BY suite.research_suite_id,graph.frequency,run.graph_run_id,run.status
                 ORDER BY graph.frequency
                """
            ),
            {"suite_ids": list(suite_ids)},
        ).mappings().all()
    return [
        {
            "research_suite_id": str(row["research_suite_id"]),
            "frequency": row["frequency"],
            "graph_run_id": str(row["graph_run_id"]) if row["graph_run_id"] else None,
            "graph_run_status": row["graph_run_status"],
            "terminal": row["graph_run_status"] in {"completed", "failed", "cancelled"},
            "result_count": int(row["result_count"]),
            "result_artifact_ids": [str(item) for item in row["result_ids"]],
        }
        for row in rows
    ]


def _stable(value: str) -> uuid.UUID:
    return uuid.uuid5(
        uuid.NAMESPACE_URL, f"bird:v0.23:etf-acceptance:v{SMOKE_VERSION}:{value}"
    )


if __name__ == "__main__":
    raise SystemExit(main())
