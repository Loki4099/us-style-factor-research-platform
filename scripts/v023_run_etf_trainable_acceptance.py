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

REGISTRY_VERSION = "0.23.4"
ACCEPTANCE_VERSION = 6
ACCEPTANCE_PROFILES: dict[str, dict[str, Any]] = {
    "return-smoke": {
        "name": "return-only LightGBM smoke",
        "feature_occurrences": (
            ("return_continuation__w5", 3),
            ("return_continuation__w20", 3),
            ("return_continuation__w60", 3),
            ("return_continuation__w252", 3),
        ),
        "target_keys": ("forward_rank_h5", "forward_rank_h10"),
        "training_preset": "expanding_daily_lightgbm_balanced_v1",
        "strategy_preset": "k2",
    },
    "revision36": {
        "name": "revision 36 exact-path LightGBM acceptance",
        "feature_occurrences": (
            ("low_illiquidity_quality__w60", 3),
            ("low_volatility__w60", 2),
            ("return_continuation__w20", 3),
        ),
        "target_keys": ("forward_rank_h10", "forward_rank_h21"),
        "training_preset": "expanding_daily_lightgbm_feature_subsample_v1",
        "strategy_preset": "k3",
    },
}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run a frozen v0.23 20-ETF LightGBM acceptance profile"
    )
    parser.add_argument("--payload-directory", type=Path, required=True)
    parser.add_argument("--max-worker-cycles", type=int, default=100)
    parser.add_argument("--profile", choices=tuple(ACCEPTANCE_PROFILES), default="return-smoke")
    parser.add_argument("--attempt", default="1")
    args = parser.parse_args()
    profile = ACCEPTANCE_PROFILES[args.profile]
    actor = f"codex-v023-etf-trainable-acceptance:{args.profile}:{args.attempt}"
    engine = create_postgres_engine(get_settings().database_url)
    try:
        drafts = GraphDraftService(engine, representative_workspace_service())
        draft = drafts.create(
            researcher_key=actor,
            draft_key=(f"etf_v023_{args.profile}_{args.attempt}_v{ACCEPTANCE_VERSION}"),
            name=f"v0.23 formal 20-ETF {profile['name']}",
            idempotency_key=_stable(args.profile, args.attempt, "create"),
            frequency="weekly",
        )
        compiled = drafts.current_compile(draft.graph_draft_id, actor_key=actor)
        if compiled is None:
            if draft.status != "draft":
                raise RuntimeError("Locked ETF trainable Draft has no compile")
            if draft.revision <= 1:
                draft = _configure(
                    engine,
                    drafts,
                    draft,
                    actor=actor,
                    profile_key=args.profile,
                    attempt=args.attempt,
                    profile=profile,
                )
            compiled = drafts.compile(
                draft.graph_draft_id,
                expected_revision=draft.revision,
                actor_key=actor,
                idempotency_key=_stable(args.profile, args.attempt, "compile"),
            )
        commands = SuiteRuntimeCommandService(engine)
        batch_service = SuiteLaunchBatchService(engine, graph_drafts=drafts, graph_suites=commands)
        batch = batch_service.submit(
            SuiteLaunchBatchRequest(
                actor_key=actor,
                idempotency_key=_stable(args.profile, args.attempt, "launch"),
                source_graph_draft_id=draft.graph_draft_id,
                source_graph_draft_revision=draft.revision,
                source_compiled_research_graph_id=compiled.compiled_research_graph_id,
                frequencies=("weekly", "monthly"),
                suite_mode="exploratory",
            )
        )
        suite_ids = tuple(uuid.UUID(str(item["research_suite_id"])) for item in batch["children"])
        worker = SuiteRuntimeWorker(
            engine, payload_directory=args.payload_directory, worker_key=actor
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
                raise RuntimeError("ETF trainable worker became idle before terminal state")
        statuses = _terminal_statuses(engine, suite_ids)
        evidence = _training_evidence(engine, suite_ids)
        report = {
            "acceptance_profile": args.profile,
            "attempt": args.attempt,
            "profile_contract": profile,
            "batch": batch_service.status(uuid.UUID(str(batch["suite_launch_batch_id"]))),
            "compiled_research_graph_id": str(compiled.compiled_research_graph_id),
            "worker_outcomes": outcomes,
            "terminal_suites": statuses,
            "training_evidence": evidence,
        }
        print(json.dumps(report, default=str, indent=2, sort_keys=True))
        incomplete = [
            item
            for item in statuses
            if item["graph_run_status"] != "completed" or item["result_count"] < 1
        ]
        if (
            incomplete
            or len(evidence) != 1
            or evidence[0]["matrix_count"] < 2
            or evidence[0]["fold_count"] < 1
            or evidence[0]["model_state_count"] < 1
            or evidence[0]["prediction_count"] < 2
            or evidence[0]["target_keys"]
            != sorted(
                "lightgbm_cross_sectional_regression__" + str(key) for key in profile["target_keys"]
            )
        ):
            raise RuntimeError(
                f"ETF {args.profile} acceptance requires nonempty training and Results"
            )
    finally:
        engine.dispose()
    return 0


def _configure(
    engine: Engine,
    drafts: GraphDraftService,
    draft: GraphDraftSnapshot,
    *,
    actor: str,
    profile_key: str,
    attempt: str,
    profile: dict[str, Any],
) -> GraphDraftSnapshot:
    with engine.connect() as connection:
        security_ids = tuple(
            connection.scalars(
                text(
                    """
                    SELECT member.security_id
                      FROM catalog.asset_registry_release release
                      JOIN lineage.artifact_dependency dependency
                        ON dependency.artifact_id=release.artifact_id
                       AND dependency.role='dataset_gate_assessment'
                      JOIN data.v022_dataset_gate_assessment gate
                        ON gate.artifact_id=dependency.depends_on_artifact_id
                       AND gate.blocker_count=0
                      JOIN catalog.universe_snapshot snapshot
                        ON snapshot.universe_history_id=gate.universe_history_id
                       AND snapshot.effective_session=(
                         SELECT max(candidate.effective_session)
                           FROM catalog.universe_snapshot candidate
                          WHERE candidate.universe_history_id=gate.universe_history_id
                       )
                      JOIN catalog.universe_snapshot_member member
                        ON member.universe_snapshot_id=snapshot.universe_snapshot_id
                     WHERE release.catalog_version=:catalog_version
                     ORDER BY member.ordinal
                    """
                ),
                {"catalog_version": REGISTRY_VERSION},
            ).all()
        )
    if len(security_ids) != 20:
        raise ValueError("ETF LightGBM acceptance requires exactly 20 formal Securities")
    events: tuple[tuple[str, dict[str, Any]], ...] = (
        ("set_asset_selection", {"security_ids": [str(item) for item in security_ids]}),
        (
            "batch_select_feature_occurrences",
            {
                "occurrences": [
                    {"feature_key": key, "stage_no": stage_no}
                    for key, stage_no in profile["feature_occurrences"]
                ]
            },
        ),
        (
            "select_aggregation_family",
            {"family_key": "lightgbm_cross_sectional_regression"},
        ),
        (
            "set_aggregation_targets",
            {
                "family_key": "lightgbm_cross_sectional_regression",
                "target_keys": list(profile["target_keys"]),
            },
        ),
        (
            "set_aggregation_training_presets",
            {
                "family_key": "lightgbm_cross_sectional_regression",
                "preset_keys": [profile["training_preset"]],
            },
        ),
        (
            "set_strategy_parameter_presets",
            {
                "strategy_key": "cross_section_rank_top_k_parity",
                "preset_keys": [profile["strategy_preset"]],
            },
        ),
        ("select_defense", {"defense_key": "none"}),
    )
    current = draft
    for ordinal, (event_type, event) in enumerate(events):
        current = drafts.apply_event(
            current.graph_draft_id,
            expected_revision=current.revision,
            actor_key=actor,
            idempotency_key=_stable(profile_key, attempt, f"event:{ordinal}:{event_type}"),
            event_type=event_type,
            event=event,
        ).snapshot
    return current


def _terminal_statuses(engine: Engine, suite_ids: tuple[uuid.UUID, ...]) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    """
                SELECT suite.research_suite_id,graph.frequency,run.graph_run_id,
                       run.status AS graph_run_status,
                       count(result.portfolio_cell_runtime_result_id) AS result_count,
                       array_remove(array_agg(DISTINCT result.artifact_id),NULL) AS result_ids
                  FROM experiment.v022_research_suite suite
                  JOIN workspace.compiled_research_graph graph USING(compiled_research_graph_id)
                  LEFT JOIN experiment.v022_research_suite_graph_run_binding binding
                    USING(research_suite_id)
                  LEFT JOIN workspace.v022_graph_run run USING(graph_run_id)
                  LEFT JOIN experiment.v022_suite_runtime_plan plan USING(graph_run_id)
                  LEFT JOIN experiment.v022_portfolio_cell_work_spec spec
                    USING(suite_runtime_plan_id)
                  LEFT JOIN experiment.v022_portfolio_cell_runtime_result result
                    ON result.graph_work_item_id=spec.graph_work_item_id
                 WHERE suite.research_suite_id=ANY(:suite_ids)
                 GROUP BY suite.research_suite_id,graph.frequency,run.graph_run_id,run.status
                 ORDER BY graph.frequency
                """
                ),
                {"suite_ids": list(suite_ids)},
            )
            .mappings()
            .all()
        )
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


def _training_evidence(engine: Engine, suite_ids: tuple[uuid.UUID, ...]) -> list[dict[str, Any]]:
    with engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    """
                WITH selected_cohorts AS (
                  SELECT DISTINCT binding.evaluation_cohort_version_id
                    FROM experiment.v022_research_suite_evaluation_cohort_binding binding
                   WHERE binding.research_suite_id=ANY(:suite_ids)
                )
                SELECT array_agg(DISTINCT matrix.evaluation_cohort_version_id)
                         AS materialized_cohort_ids,
                       array_agg(DISTINCT target.target_key ORDER BY target.target_key)
                         AS target_keys,
                       count(DISTINCT matrix.training_matrix_id) AS matrix_count,
                       count(DISTINCT fold.training_fold_id) AS fold_count,
                       count(DISTINCT state.fitted_model_state_id) AS model_state_count,
                       count(DISTINCT prediction.oof_prediction_id) AS prediction_count
                  FROM selected_cohorts cohort
                  JOIN aggregation.v022_training_matrix matrix
                    USING(evaluation_cohort_version_id)
                  JOIN aggregation.target_version target_version
                    USING(target_version_id)
                  JOIN aggregation.target_definition target
                    USING(target_definition_id)
                  LEFT JOIN aggregation.v022_training_fold fold
                    ON fold.training_matrix_id=matrix.training_matrix_id
                  LEFT JOIN aggregation.v022_fitted_model_state state
                    ON state.training_fold_id=fold.training_fold_id
                  LEFT JOIN aggregation.v022_oof_prediction prediction
                    ON prediction.base_learner_spec_id=state.base_learner_spec_id
                """
                ),
                {"suite_ids": list(suite_ids)},
            )
            .mappings()
            .all()
        )
    return [
        {
            "scope": "shared_daily_training_closure_consumed_by_weekly_and_monthly",
            "materialized_cohort_ids": [str(item) for item in row["materialized_cohort_ids"]],
            "target_keys": list(row["target_keys"]),
            "matrix_count": int(row["matrix_count"]),
            "fold_count": int(row["fold_count"]),
            "model_state_count": int(row["model_state_count"]),
            "prediction_count": int(row["prediction_count"]),
        }
        for row in rows
    ]


def _stable(profile_key: str, attempt: str, value: str) -> uuid.UUID:
    return uuid.uuid5(
        uuid.NAMESPACE_URL,
        (f"bird:v0.23:etf-lightgbm:v{ACCEPTANCE_VERSION}:{profile_key}:{attempt}:{value}"),
    )


if __name__ == "__main__":
    raise SystemExit(main())
