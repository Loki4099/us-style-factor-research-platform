from __future__ import annotations

import argparse
import json
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import Engine, text

from scripts.v023_run_etf_trainable_acceptance import (
    ACCEPTANCE_PROFILES,
    REGISTRY_VERSION,
    _terminal_statuses,
    _training_evidence,
)
from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.runtime.runtime_contract import INTERMEDIATE_NUMERIC_ENCODING_VERSION
from style_rotation.runtime.suite_runtime_commands import SUITE_RUNTIME_EXECUTOR_VERSION
from style_rotation.runtime.suite_runtime_planner import (
    PROCESSING_RUNTIME_EXECUTOR_VERSION,
    RUNTIME_CATALOG_VERSION,
)

PROFILE_KEY = "revision36"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run the frozen revision-36 ETF configuration through the public HTTP API"
    )
    parser.add_argument("--api-base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--max-wait-seconds", type=int, default=1200)
    parser.add_argument("--report-path", type=Path)
    args = parser.parse_args()
    if args.max_wait_seconds < 30:
        raise ValueError("max-wait-seconds must be at least 30")

    profile = ACCEPTANCE_PROFILES[PROFILE_KEY]
    engine = create_postgres_engine(get_settings().database_url)
    report: dict[str, Any]
    try:
        security_ids = _formal_etf_security_ids(engine)
        events = _configuration_events(security_ids, profile)
        with httpx.Client(base_url=args.api_base_url, timeout=60.0) as client:
            session = _get(client, "/api/v2/session")
            actor = str(session["actor_key"])
            readiness = _get(client, "/api/v2/workspace/graph-suite-runtime/readiness")
            expected_worker_key = (
                "current-suite-worker-local"
                f"|suite={SUITE_RUNTIME_EXECUTOR_VERSION}"
                f"|processing={PROCESSING_RUNTIME_EXECUTOR_VERSION}"
                f"|catalog={RUNTIME_CATALOG_VERSION}"
                f"|encoding={INTERMEDIATE_NUMERIC_ENCODING_VERSION}"
            )
            if not readiness["ready"] or readiness["worker_key"] != expected_worker_key:
                raise RuntimeError("Suite Worker runtime attestation does not match this build")
            draft = _post(
                client,
                "/api/v2/workspace/graph-drafts",
                {
                    "researcher_key": actor,
                    "draft_key": f"etf_revision36_http_{args.attempt}",
                    "name": f"ETF revision 36 HTTP acceptance {args.attempt}",
                    "idempotency_key": str(_stable(args.attempt, "create")),
                    "frequency": "weekly",
                    "asset_context_key": None,
                    "data_input_keys": [],
                },
            )
            applied_event_count = int(draft["revision"]) - 1
            if applied_event_count < 0 or applied_event_count > len(events):
                raise RuntimeError("Revision-36 Draft has an unexpected revision")
            for ordinal, (event_type, event) in enumerate(events[applied_event_count:]):
                event_ordinal = applied_event_count + ordinal
                draft = _post(
                    client,
                    f"/api/v2/workspace/graph-drafts/{draft['graph_draft_id']}/events",
                    {
                        "expected_revision": draft["revision"],
                        "actor_key": actor,
                        "idempotency_key": str(
                            _stable(args.attempt, f"event:{event_ordinal}:{event_type}")
                        ),
                        "event_type": event_type,
                        "event": event,
                    },
                )
            compiled = _post(
                client,
                f"/api/v2/workspace/graph-drafts/{draft['graph_draft_id']}/compile",
                {
                    "expected_revision": draft["revision"],
                    "actor_key": actor,
                    "idempotency_key": str(_stable(args.attempt, "compile")),
                },
            )
            batch = _post(
                client,
                "/api/v2/workspace/graph-suite-launch-batches",
                {
                    "source_graph_draft_id": draft["graph_draft_id"],
                    "source_graph_draft_revision": draft["revision"],
                    "source_compiled_research_graph_id": compiled["compiled_research_graph_id"],
                    "actor_key": actor,
                    "idempotency_key": str(_stable(args.attempt, "launch")),
                    "frequencies": ["weekly", "monthly"],
                    "suite_mode": "exploratory",
                },
            )
            batch, observations = _wait_for_batch(
                client,
                str(batch["suite_launch_batch_id"]),
                max_wait_seconds=args.max_wait_seconds,
            )
            suite_ids = tuple(
                uuid.UUID(str(item["research_suite_id"]))
                for item in batch["children"]
                if item["research_suite_id"] is not None
            )
            public_suite_statuses = [
                _get(client, f"/api/v2/workspace/graph-suites/{suite_id}") for suite_id in suite_ids
            ]
            public_results = [
                _get(client, f"/api/v2/workspace/graph-suites/{suite_id}/results")
                for suite_id in suite_ids
            ]

        report = {
            "acceptance_contract": "etf_revision36_http_cold_warm_v1",
            "attempt": args.attempt,
            "authenticated_actor_key": actor,
            "runtime_attestation": {
                "suite_runtime": SUITE_RUNTIME_EXECUTOR_VERSION,
                "processing_runtime": PROCESSING_RUNTIME_EXECUTOR_VERSION,
                "catalog_version": RUNTIME_CATALOG_VERSION,
                "encoding_version": INTERMEDIATE_NUMERIC_ENCODING_VERSION,
                "readiness": readiness,
            },
            "configuration": {
                "profile": PROFILE_KEY,
                "asset_count": len(security_ids),
                **profile,
            },
            "draft": {
                "graph_draft_id": draft["graph_draft_id"],
                "revision": draft["revision"],
                "status": draft["status"],
            },
            "compiled_research_graph_id": compiled["compiled_research_graph_id"],
            "batch": batch,
            "batch_observations": observations,
            "public_suite_statuses": public_suite_statuses,
            "public_results": [_public_result_summary(item) for item in public_results],
            "database_suite_statuses": _terminal_statuses(engine, suite_ids),
            "training_evidence": _training_evidence(engine, suite_ids),
            "failure_state": _failure_state(engine, suite_ids),
        }
        _validate_report(report)
    finally:
        engine.dispose()

    rendered = json.dumps(report, default=str, ensure_ascii=False, indent=2, sort_keys=True)
    if args.report_path is not None:
        args.report_path.parent.mkdir(parents=True, exist_ok=True)
        args.report_path.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0


def _formal_etf_security_ids(engine: Engine) -> tuple[uuid.UUID, ...]:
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
    if len(security_ids) != 20 or len(set(security_ids)) != 20:
        raise RuntimeError("Revision-36 acceptance requires exactly 20 formal ETF Securities")
    return security_ids


def _configuration_events(
    security_ids: tuple[uuid.UUID, ...], profile: dict[str, Any]
) -> tuple[tuple[str, dict[str, Any]], ...]:
    return (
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


def _wait_for_batch(
    client: httpx.Client, batch_id: str, *, max_wait_seconds: int
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    deadline = time.monotonic() + max_wait_seconds
    observations: list[dict[str, Any]] = []
    prior_signature: tuple[object, ...] | None = None
    while True:
        batch = _get(client, f"/api/v2/workspace/graph-suite-launch-batches/{batch_id}")
        signature = (
            batch["status"],
            tuple(
                (
                    item["frequency"],
                    item["status"],
                    item["terminal"],
                    item["total"],
                    item["failure_code"],
                )
                for item in batch["children"]
            ),
        )
        if signature != prior_signature:
            observations.append(
                {
                    "elapsed_seconds": round(max_wait_seconds - (deadline - time.monotonic()), 3),
                    "status": batch["status"],
                    "children": batch["children"],
                }
            )
            prior_signature = signature
        if batch["status"] in {"completed", "failed", "cancelled"}:
            return batch, observations
        if time.monotonic() >= deadline:
            raise TimeoutError(f"Suite launch batch {batch_id} exceeded its acceptance budget")
        time.sleep(1.0)


def _failure_state(engine: Engine, suite_ids: tuple[uuid.UUID, ...]) -> dict[str, int]:
    if not suite_ids:
        return {"planning_failures": 0, "running_node_runs": 0}
    with engine.connect() as connection:
        planning_failures = connection.scalar(
            text(
                """
                SELECT count(*)
                  FROM experiment.v023_suite_runtime_planning_failure
                 WHERE research_suite_id=ANY(:suite_ids)
                """
            ),
            {"suite_ids": list(suite_ids)},
        )
        running_node_runs = connection.scalar(
            text(
                """
                SELECT count(DISTINCT node.node_run_id)
                  FROM experiment.v022_research_suite_graph_run_binding suite_binding
                  JOIN processing.graph_run_node_binding node_binding
                    USING(graph_run_id)
                  JOIN processing.node_run node USING(node_run_id)
                 WHERE suite_binding.research_suite_id=ANY(:suite_ids)
                   AND node.status='running'
                """
            ),
            {"suite_ids": list(suite_ids)},
        )
    return {
        "planning_failures": int(planning_failures or 0),
        "running_node_runs": int(running_node_runs or 0),
    }


def _public_result_summary(document: dict[str, Any]) -> dict[str, Any]:
    results = document.get("results", [])
    return {
        "research_suite_id": document.get("research_suite_id"),
        "compiled_research_graph_id": document.get("compiled_research_graph_id"),
        "status": document.get("status"),
        "complete": document.get("complete"),
        "result_count": document.get("result_count"),
        "expected_result_count": document.get("expected_result_count"),
        "result_artifact_ids": [item.get("result_artifact_id") for item in results],
        "quality_statuses": [item.get("quality_status") for item in results],
        "effective_ranges": [
            {"start": item.get("effective_start"), "end": item.get("effective_end")}
            for item in results
        ],
    }


def _validate_report(report: dict[str, Any]) -> None:
    batch = report["batch"]
    if batch["status"] != "completed":
        raise RuntimeError(
            f"Revision-36 batch failed: {batch.get('failure_code')} {batch.get('failure_summary')}"
        )
    if len(batch["children"]) != 2 or any(
        item["status"] != "completed" for item in batch["children"]
    ):
        raise RuntimeError("Revision-36 acceptance requires completed weekly and monthly children")
    statuses = report["database_suite_statuses"]
    if len(statuses) != 2 or any(
        item["graph_run_status"] != "completed" or item["result_count"] < 1 for item in statuses
    ):
        raise RuntimeError("Revision-36 acceptance requires two completed Results")
    training = report["training_evidence"]
    expected_targets = [
        "lightgbm_cross_sectional_regression__forward_rank_h10",
        "lightgbm_cross_sectional_regression__forward_rank_h21",
    ]
    if (
        len(training) != 1
        or not set(expected_targets).issubset(training[0]["target_keys"])
        or training[0]["fold_count"] < 1
        or training[0]["model_state_count"] < 1
        or training[0]["prediction_count"] < 2
    ):
        raise RuntimeError("Revision-36 acceptance lacks its exact LightGBM closure")
    if report["failure_state"] != {"planning_failures": 0, "running_node_runs": 0}:
        raise RuntimeError("Revision-36 acceptance left planning failures or running Node Runs")
    if len(report["public_results"]) != 2:
        raise RuntimeError("Revision-36 Results are not queryable through the public API")


def _get(client: httpx.Client, path: str) -> dict[str, Any]:
    response = client.get(path)
    response.raise_for_status()
    return dict(response.json())


def _post(client: httpx.Client, path: str, document: dict[str, Any]) -> dict[str, Any]:
    response = client.post(path, json=document)
    response.raise_for_status()
    return dict(response.json())


def _stable(attempt: str, value: str) -> uuid.UUID:
    return uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"bird:v0.23:etf-revision36-http:v1:{attempt}:{value}",
    )


if __name__ == "__main__":
    raise SystemExit(main())
