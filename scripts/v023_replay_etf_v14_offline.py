from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import ipaddress
import json
import socket
import sys
from pathlib import Path
from typing import Any

import v023_run_etf_acceptance_suites as acceptance
from sqlalchemy import Engine, text

from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine

SUITE_IDS = (
    "15b70164-50b3-5638-8677-3364f750f40e",
    "640bd831-990d-5c08-ae0a-22a9355dc7db",
)
EVIDENCE_PATH = Path(
    "v0.23/evidence/2026-08-23_v023_v14_offline_replay.v1.json"
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Replay the completed ETF v14 acceptance with external sockets denied"
    )
    parser.add_argument("--payload-directory", type=Path, required=True)
    args = parser.parse_args()

    connections: list[dict[str, Any]] = []
    sys.addaudithook(_offline_socket_guard(connections))
    with socket.create_connection(("127.0.0.1", 55433), timeout=2):
        pass
    try:
        socket.create_connection(("198.51.100.1", 443), timeout=2)
    except PermissionError:
        pass
    else:
        raise RuntimeError("offline socket guard did not reject the external probe")
    replay_connection_start = len(connections)
    engine = create_postgres_engine(get_settings().database_url)
    try:
        before = _snapshot(engine)
        stdout = io.StringIO()
        original_argv = sys.argv
        try:
            sys.argv = [
                "v023_run_etf_acceptance_suites.py",
                "--payload-directory",
                str(args.payload_directory),
            ]
            with contextlib.redirect_stdout(stdout):
                exit_code = acceptance.main()
        finally:
            sys.argv = original_argv
        after = _snapshot(engine)
    finally:
        engine.dispose()

    if exit_code != 0:
        raise RuntimeError(f"v14 replay returned {exit_code}")
    if before != after:
        raise RuntimeError("v14 offline replay changed an immutable binding or result")
    replay_connections = connections[replay_connection_start:]
    external = [item for item in replay_connections if item["scope"] == "external"]
    if external:
        raise RuntimeError("v14 replay attempted an external network connection")

    snapshot_fingerprint = _fingerprint(before)
    evidence = {
        "contract": "v023_etf_v14_offline_replay_v1",
        "network_policy": "deny_external_allow_loopback_postgresql",
        "guard_self_test": {
            "loopback_allowed": True,
            "external_probe_address": "198.51.100.1:443",
            "external_probe_denied": True,
        },
        "runtime_external_connection_attempt_count": 0,
        "loopback_connection_count": sum(
            item["scope"] == "loopback" for item in replay_connections
        ),
        "suite_ids": list(SUITE_IDS),
        "acceptance_output": json.loads(stdout.getvalue()),
        "before_snapshot_fingerprint": snapshot_fingerprint,
        "after_snapshot_fingerprint": _fingerprint(after),
        "identical": True,
        "snapshot": _compact_snapshot(after),
    }
    EVIDENCE_PATH.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE_PATH.write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "evidence_path": str(EVIDENCE_PATH),
                "evidence_fingerprint": _fingerprint(evidence),
                "snapshot_fingerprint": snapshot_fingerprint,
                "loopback_connection_count": evidence["loopback_connection_count"],
                "runtime_external_connection_attempt_count": 0,
                "external_guard_probe_denied": True,
                "suite_count": len(after["suites"]),
                "result_count": len(after["results"]),
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def _offline_socket_guard(connections: list[dict[str, Any]]):
    def audit(event: str, args: tuple[Any, ...]) -> None:
        if event != "socket.connect":
            return
        address = args[1] if len(args) > 1 else None
        host = address[0] if isinstance(address, tuple) and address else address
        scope = "external"
        if isinstance(host, str):
            if host.lower() == "localhost":
                scope = "loopback"
            else:
                try:
                    if ipaddress.ip_address(host).is_loopback:
                        scope = "loopback"
                except ValueError:
                    pass
        connections.append({"address": str(address), "scope": scope})
        if scope != "loopback":
            raise PermissionError(f"offline replay denied socket.connect to {address!r}")

    return audit


def _snapshot(engine: Engine) -> dict[str, Any]:
    with engine.connect() as connection:
        suites = connection.execute(
            text(
                """
                SELECT suite.research_suite_id,graph.frequency,
                       suite.compiled_research_graph_id,graph.graph_fingerprint,
                       graph.asset_context_fingerprint,
                       graph.resolved_data_binding_fingerprint,
                       run.graph_run_id,run.status AS graph_run_status,
                       plan.plan_fingerprint,
                       context.benchmark_dataset_publication_id AS dataset_id,
                       context.benchmark_dataset_artifact_id AS dataset_artifact_id,
                       spec.specification_document->>'evaluation_cohort_version_id'
                         AS cohort_id,
                       spec.specification_document
                         ->>'evaluation_cohort_runtime_contract_id' AS runtime_mask_id,
                       spec.specification_document
                         ->>'evaluation_cohort_runtime_fingerprint'
                         AS runtime_mask_fingerprint
                  FROM experiment.v022_research_suite suite
                  JOIN workspace.compiled_research_graph graph
                    ON graph.compiled_research_graph_id=suite.compiled_research_graph_id
                  JOIN experiment.v022_research_suite_graph_run_binding binding
                    ON binding.research_suite_id=suite.research_suite_id
                  JOIN workspace.v022_graph_run run ON run.graph_run_id=binding.graph_run_id
                  JOIN experiment.v022_suite_runtime_plan plan
                    ON plan.graph_run_id=run.graph_run_id
                  JOIN experiment.v022_portfolio_cell_work_spec spec
                    ON spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                  JOIN experiment.v022_portfolio_evaluation_data_context context
                    ON context.portfolio_evaluation_data_context_id=
                       spec.portfolio_evaluation_data_context_id
                 WHERE suite.research_suite_id=ANY(:suite_ids)
                 ORDER BY graph.frequency
                """
            ),
            {"suite_ids": list(SUITE_IDS)},
        ).mappings().all()
        results = connection.execute(
            text(
                """
                SELECT suite.research_suite_id,graph.frequency,result.artifact_id,
                       artifact.semantic_fingerprint AS artifact_semantic_fingerprint,
                       artifact.content_hash AS artifact_content_hash,
                       result.payload_manifest_id,result.manifest_hash,
                       result.result_fingerprint,result.logical_payload_fingerprint,
                       result.artifact_semantic_fingerprint AS result_semantic_fingerprint,
                       result.effective_start,result.effective_end,
                       result.metric_document,result.result_document,
                       manifest.logical_payload_fingerprint AS manifest_payload_fingerprint,
                       manifest.byte_size AS manifest_byte_size,
                       manifest.row_or_item_count AS manifest_row_count,
                       COALESCE(jsonb_agg(jsonb_build_object(
                         'ordinal',manifest_partition.ordinal,
                         'object_content_hash',payload_object.object_content_hash,
                         'byte_size',payload_object.byte_size,
                         'verification_status',payload_object.verification_status
                       ) ORDER BY manifest_partition.ordinal)
                       FILTER (WHERE payload_object.payload_object_id IS NOT NULL),'[]')
                         AS payload_objects
                  FROM experiment.v022_research_suite suite
                  JOIN workspace.compiled_research_graph graph
                    ON graph.compiled_research_graph_id=suite.compiled_research_graph_id
                  JOIN experiment.v022_research_suite_graph_run_binding binding
                    ON binding.research_suite_id=suite.research_suite_id
                  JOIN experiment.v022_suite_runtime_plan plan
                    ON plan.graph_run_id=binding.graph_run_id
                  JOIN experiment.v022_portfolio_cell_work_spec spec
                    ON spec.suite_runtime_plan_id=plan.suite_runtime_plan_id
                  JOIN experiment.v022_portfolio_cell_runtime_result result
                    ON result.graph_work_item_id=spec.graph_work_item_id
                  JOIN lineage.artifact artifact ON artifact.artifact_id=result.artifact_id
                  JOIN data.payload_manifest manifest
                    ON manifest.payload_manifest_id=result.payload_manifest_id
                  LEFT JOIN data.payload_manifest_partition manifest_partition
                    ON manifest_partition.payload_manifest_id=manifest.payload_manifest_id
                  LEFT JOIN data.payload_partition payload_partition
                    ON payload_partition.payload_partition_id=
                       manifest_partition.payload_partition_id
                  LEFT JOIN data.payload_object payload_object
                    ON payload_object.payload_object_id=payload_partition.payload_object_id
                 WHERE suite.research_suite_id=ANY(:suite_ids)
                 GROUP BY suite.research_suite_id,graph.frequency,result.artifact_id,
                          artifact.semantic_fingerprint,artifact.content_hash,
                          result.payload_manifest_id,result.manifest_hash,
                          result.result_fingerprint,result.logical_payload_fingerprint,
                          result.artifact_semantic_fingerprint,result.effective_start,
                          result.effective_end,result.metric_document,result.result_document,
                          manifest.logical_payload_fingerprint,manifest.byte_size,
                          manifest.row_or_item_count
                 ORDER BY graph.frequency
                """
            ),
            {"suite_ids": list(SUITE_IDS)},
        ).mappings().all()
    result_documents = [_jsonable(dict(row)) for row in results]
    for item in result_documents:
        item["pnl_fingerprint"] = _fingerprint(
            {
                key: item["result_document"][key]
                for key in (
                    "gross_path",
                    "net_path",
                    "benchmark_gross_path",
                    "benchmark_net_path",
                )
            }
        )
    return {
        "suites": [_jsonable(dict(row)) for row in suites],
        "results": result_documents,
    }


def _jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _compact_snapshot(snapshot: dict[str, Any]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    for source in snapshot["results"]:
        item = {
            key: value
            for key, value in source.items()
            if key not in {"metric_document", "result_document"}
        }
        item["metric_document_fingerprint"] = _fingerprint(
            source["metric_document"]
        )
        item["result_document_fingerprint"] = _fingerprint(
            source["result_document"]
        )
        results.append(item)
    return {"suites": snapshot["suites"], "results": results}


def _fingerprint(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
