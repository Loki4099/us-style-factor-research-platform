from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Literal

import httpx
from sqlalchemy import Engine, text

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.v023_run_etf_revision36_http_acceptance import (
    _formal_etf_security_ids,
    _get,
    _wait_for_batch,
)
from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.runtime.runtime_contract import INTERMEDIATE_NUMERIC_ENCODING_VERSION
from style_rotation.runtime.suite_runtime_commands import SUITE_RUNTIME_EXECUTOR_VERSION
from style_rotation.runtime.suite_runtime_planner import (
    PROCESSING_RUNTIME_EXECUTOR_VERSION,
    RUNTIME_CATALOG_VERSION,
)

_STOCK_REGISTRY_VERSION = "0.22.3"
_FACTOR_ID = "core.total_return.w252"
_AGGREGATION = "single_signal_identity"
_DEFENSE = "rsp_spy63_p00"


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Run the frozen WP1 stock/ETF Momentum252 + P00 characterization "
            "through the public HTTP API"
        )
    )
    parser.add_argument("--api-base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--attempt", required=True)
    parser.add_argument("--scenario", choices=("stock", "etf", "both"), default="both")
    parser.add_argument("--compile-only", action="store_true")
    parser.add_argument("--max-wait-seconds", type=int, default=1200)
    parser.add_argument("--report-path", type=Path)
    args = parser.parse_args()
    if args.max_wait_seconds < 30:
        raise ValueError("max-wait-seconds must be at least 30")

    engine = create_postgres_engine(get_settings().database_url)
    try:
        scenarios: tuple[Literal["stock", "etf"], ...] = (
            ("stock", "etf")
            if args.scenario == "both"
            else (args.scenario,)
        )
        with httpx.Client(base_url=args.api_base_url, timeout=60.0) as client:
            session = _get(client, "/api/v2/session")
            actor = str(session["actor_key"])
            readiness = _get(client, "/api/v2/workspace/graph-suite-runtime/readiness")
            _validate_readiness(readiness)
            reports = [
                _run_scenario(
                    client,
                    engine,
                    actor=actor,
                    attempt=args.attempt,
                    scenario=scenario,
                    compile_only=args.compile_only,
                    max_wait_seconds=args.max_wait_seconds,
                )
                for scenario in scenarios
            ]
        report: dict[str, Any] = {
            "acceptance_contract": "v023_wp1_momentum252_p00_golden_v1",
            "attempt": args.attempt,
            "authenticated_actor_key": actor,
            "runtime_attestation": {
                "suite_runtime": SUITE_RUNTIME_EXECUTOR_VERSION,
                "processing_runtime": PROCESSING_RUNTIME_EXECUTOR_VERSION,
                "catalog_version": RUNTIME_CATALOG_VERSION,
                "encoding_version": INTERMEDIATE_NUMERIC_ENCODING_VERSION,
                "readiness": readiness,
            },
            "compile_only": args.compile_only,
            "scenarios": reports,
        }
    finally:
        engine.dispose()

    rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
    if args.report_path is not None:
        args.report_path.parent.mkdir(parents=True, exist_ok=True)
        args.report_path.write_text(rendered + "\n", encoding="utf-8")
    _validate_report(report)
    print(rendered)
    return 0


def _run_scenario(
    client: httpx.Client,
    engine: Engine,
    *,
    actor: str,
    attempt: str,
    scenario: Literal["stock", "etf"],
    compile_only: bool,
    max_wait_seconds: int,
) -> dict[str, Any]:
    security_ids = (
        _formal_stock_security_ids(engine)
        if scenario == "stock"
        else _formal_etf_security_ids(engine)
    )
    events = _configuration_events(security_ids, scenario=scenario)
    draft = _post_document(
        client,
        "/api/v2/workspace/graph-drafts",
        {
            "researcher_key": actor,
            "draft_key": f"wp1_{scenario}_momentum252_p00_{attempt}",
            "name": f"WP1 {scenario} Momentum252 P00 {attempt}",
            "idempotency_key": str(_stable(attempt, scenario, "create")),
            "frequency": "weekly",
            "asset_context_key": None,
            "data_input_keys": [],
        },
    )
    applied = int(draft["revision"]) - 1
    if applied < 0 or applied > len(events):
        raise RuntimeError(f"{scenario} Draft has an unexpected revision")
    for ordinal, (event_type, event) in enumerate(events[applied:], start=applied):
        draft = _post_document(
            client,
            f"/api/v2/workspace/graph-drafts/{draft['graph_draft_id']}/events",
            {
                "expected_revision": draft["revision"],
                "actor_key": actor,
                "idempotency_key": str(
                    _stable(attempt, scenario, f"event:{ordinal}:{event_type}")
                ),
                "event_type": event_type,
                "event": event,
            },
        )
    if draft.get("derived_view", {}).get("blockers"):
        raise RuntimeError(
            f"{scenario} Draft remains blocked: "
            f"{draft['derived_view']['blockers']}"
        )
    compiled = _post_document(
        client,
        f"/api/v2/workspace/graph-drafts/{draft['graph_draft_id']}/compile",
        {
            "expected_revision": draft["revision"],
            "actor_key": actor,
            "idempotency_key": str(_stable(attempt, scenario, "compile")),
        },
    )
    result: dict[str, Any] = {
        "scenario": scenario,
        "asset_count": len(security_ids),
        "factor_definition_id": _FACTOR_ID,
        "signal_transforms": [{"transform": "cs_rank", "direction": 1}],
        "aggregation_family_key": _AGGREGATION,
        "strategy_variant_key": _strategy(scenario)[0],
        "strategy_preset_key": _strategy(scenario)[1],
        "defense_key": _DEFENSE,
        "graph_draft_id": draft["graph_draft_id"],
        "graph_draft_revision": draft["revision"],
        "compiled_research_graph_id": compiled["compiled_research_graph_id"],
        "blockers": draft.get("derived_view", {}).get("blockers", []),
    }
    if compile_only:
        return result

    batch = _post_document(
        client,
        "/api/v2/workspace/graph-suite-launch-batches",
        {
            "source_graph_draft_id": draft["graph_draft_id"],
            "source_graph_draft_revision": draft["revision"],
            "source_compiled_research_graph_id": compiled["compiled_research_graph_id"],
            "actor_key": actor,
            "idempotency_key": str(_stable(attempt, scenario, "launch")),
            "frequencies": ["weekly", "monthly"],
            "suite_mode": "exploratory",
        },
    )
    batch, observations = _wait_for_batch(
        client,
        str(batch["suite_launch_batch_id"]),
        max_wait_seconds=max_wait_seconds,
    )
    suites: list[dict[str, Any]] = []
    for child in batch["children"]:
        suite_id = str(child["research_suite_id"])
        status = _get(client, f"/api/v2/workspace/graph-suites/{suite_id}")
        results: dict[str, Any] = (
            _get(client, f"/api/v2/workspace/graph-suites/{suite_id}/results")
            if status["status"] == "completed"
            else {
                "result_count": 0,
                "expected_result_count": 1,
                "complete": False,
                "results": [],
            }
        )
        downloads = []
        for item in results.get("results", []):
            artifact_id = str(item["result_artifact_id"])
            response = client.get(
                f"/api/v2/workspace/graph-suites/{suite_id}/results/"
                f"{artifact_id}/download.json"
            )
            response.raise_for_status()
            document = response.json()
            downloads.append(
                {
                    "result_artifact_id": artifact_id,
                    "content_type": response.headers.get("content-type"),
                    "byte_size": len(response.content),
                    "contract_version": document.get("contract_version"),
                    "suite_status": document.get("suite_status"),
                }
            )
        suites.append(
            {
                "research_suite_id": suite_id,
                "frequency": child["frequency"],
                "status": status["status"],
                "status_counts": status["status_counts"],
                "failure_details": status.get("failure_details"),
                "failure_work_kind": status.get("failure_work_kind"),
                "result_count": results["result_count"],
                "expected_result_count": results["expected_result_count"],
                "complete": results["complete"],
                "downloads": downloads,
            }
        )
    result["batch"] = batch
    result["batch_observations"] = observations
    result["suites"] = suites
    return result


def _formal_stock_security_ids(engine: Engine) -> tuple[uuid.UUID, ...]:
    with engine.connect() as connection:
        security_ids = tuple(
            connection.scalars(
                text(
                    """
                    WITH latest_dataset AS (
                        SELECT publication.dataset_publication_id
                          FROM data.dataset_publication publication
                          JOIN lineage.artifact artifact
                            ON artifact.artifact_id=publication.artifact_id
                           AND artifact.status='published'
                         WHERE publication.dataset_key=
                               'us_sp500_historical_daily_free_research_v1'
                         ORDER BY publication.version_number DESC,
                                  publication.dataset_publication_id DESC
                         LIMIT 1
                    )
                    SELECT profile.security_id
                      FROM latest_dataset
                      JOIN data.dataset_coverage coverage
                        ON coverage.dataset_publication_id=
                           latest_dataset.dataset_publication_id
                      JOIN catalog.security security
                        ON security.legacy_asset_id=coverage.asset_id
                      JOIN catalog.security_profile profile
                        ON profile.security_id=security.security_id
                      JOIN catalog.asset_category category
                        ON category.asset_category_id=profile.asset_category_id
                      JOIN catalog.asset_registry_release release
                        ON release.asset_registry_release_id=
                           profile.asset_registry_release_id
                      JOIN lineage.artifact registry_artifact
                        ON registry_artifact.artifact_id=release.artifact_id
                       AND registry_artifact.status='published'
                     WHERE release.catalog_version=:catalog_version
                       AND category.category_key='stocks'
                       AND profile.tradability='tradable'
                       AND profile.target_maturity IN (
                         'research_ready','strategy_ready','product_eligible_input'
                       )
                     GROUP BY profile.security_id,profile.ordinal
                     ORDER BY profile.ordinal
                    """
                ),
                {"catalog_version": _STOCK_REGISTRY_VERSION},
            ).all()
        )
    if len(security_ids) < 20 or len(set(security_ids)) != len(security_ids):
        raise RuntimeError("WP1 stock acceptance requires a unique formal Top20-capable pool")
    return security_ids


def _configuration_events(
    security_ids: tuple[uuid.UUID, ...],
    *,
    scenario: Literal["stock", "etf"],
) -> tuple[tuple[str, dict[str, Any]], ...]:
    strategy_key, preset_key = _strategy(scenario)
    return (
        ("set_asset_selection", {"security_ids": [str(item) for item in security_ids]}),
        (
            "set_v023_feature_selection",
            {
                "asset_type": scenario,
                "pack_keys": [],
                "explicit_definition_ids": [_FACTOR_ID],
                "broadcast_context": False,
            },
        ),
        (
            "set_v023_signal_views",
            {
                "signal_views": [
                    {
                        "definition_id": _FACTOR_ID,
                        "transforms": [{"transform": "cs_rank", "direction": 1}],
                    }
                ]
            },
        ),
        ("select_aggregation_family", {"family_key": _AGGREGATION}),
        (
            "set_strategy_parameter_presets",
            {"strategy_key": strategy_key, "preset_keys": [preset_key]},
        ),
        ("select_defense", {"defense_key": _DEFENSE}),
    )


def _strategy(scenario: Literal["stock", "etf"]) -> tuple[str, str]:
    if scenario == "stock":
        return "cross_section_rank_top_k_large_cap_multi_frequency", "k20"
    return "cross_section_rank_top_k_parity", "k3"


def _validate_readiness(readiness: dict[str, Any]) -> None:
    expected_worker_key = (
        "current-suite-worker-local"
        f"|suite={SUITE_RUNTIME_EXECUTOR_VERSION}"
        f"|processing={PROCESSING_RUNTIME_EXECUTOR_VERSION}"
        f"|catalog={RUNTIME_CATALOG_VERSION}"
        f"|encoding={INTERMEDIATE_NUMERIC_ENCODING_VERSION}"
    )
    if not readiness["ready"] or readiness["worker_key"] != expected_worker_key:
        raise RuntimeError("Suite Worker runtime attestation does not match this build")


def _post_document(
    client: httpx.Client, path: str, document: dict[str, Any]
) -> dict[str, Any]:
    response = client.post(path, json=document)
    if response.is_error:
        raise RuntimeError(
            f"POST {path} returned {response.status_code}: {response.text}"
        )
    return dict(response.json())


def _validate_report(report: dict[str, Any]) -> None:
    if report["compile_only"]:
        return
    for scenario in report["scenarios"]:
        batch = scenario["batch"]
        if batch["status"] != "completed":
            raise RuntimeError(
                f"{scenario['scenario']} batch failed: "
                f"{batch.get('failure_code')} {batch.get('failure_summary')}"
            )
        suites = scenario["suites"]
        if len(suites) != 2 or {item["frequency"] for item in suites} != {
            "weekly",
            "monthly",
        }:
            raise RuntimeError("WP1 acceptance requires weekly and monthly Suites")
        for suite in suites:
            if suite["status"] != "completed" or not suite["complete"]:
                raise RuntimeError("WP1 acceptance requires completed Suite results")
            if suite["result_count"] < 1 or not suite["downloads"]:
                raise RuntimeError("WP1 acceptance requires downloadable frozen results")
            if any(item["suite_status"] != "completed" for item in suite["downloads"]):
                raise RuntimeError("WP1 exported result does not identify a completed Suite")


def _stable(attempt: str, scenario: str, value: str) -> uuid.UUID:
    return uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"bird:v0.23:wp1-golden:v1:{attempt}:{scenario}:{value}",
    )


if __name__ == "__main__":
    raise SystemExit(main())
