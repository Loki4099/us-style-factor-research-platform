from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any, cast

from fastapi.testclient import TestClient

from style_rotation.api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp6-api-frontend-baseline.v0.24.json"
ACCEPTANCE_CASES = (
    ROOT / "tests" / "fixtures" / "v024" / "wp6_api_frontend_acceptance_cases.v0.24.json"
)
FRONTEND_SOURCE = ROOT / "frontend" / "src"
FRONTEND_DIST = ROOT / "frontend" / "dist"
HTTP_METHODS = {"delete", "get", "head", "options", "patch", "post", "put", "trace"}
MEASURED_ENDPOINTS = (
    "/api/v2/health",
    "/api/v2/runtime-status",
    "/api/v2/capabilities",
    "/api/v2/current/research-methods",
    "/api/v2/current/factor-library?asset_type=stock&scope=asset&limit=200",
    "/favicon.ico",
    "/",
)
STALE_CSS_MARKERS = (
    ".experiment-detail-strip",
    ".product-ranking",
    ".compare-selector",
    ".decision-assets",
    ".workspace-control-strip",
    ".signal-card",
    ".model-card",
)
MANUAL_RESEARCH_INTERFACES = (
    "ResearchModelDefinition",
    "ResearchNamedPreset",
    "ResearchStrategyDefinition",
    "ResearchDefenseDefinition",
    "ResearchMethods",
    "CurrentResearchMethodCatalog",
)


def _relative(path: Path) -> str:
    return str(path.relative_to(ROOT)).replace("\\", "/")


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _sha256(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _file_record(path: Path) -> dict[str, object]:
    data = path.read_bytes()
    text = data.decode("utf-8")
    return {
        "path": _relative(path),
        "byte_count": len(data),
        "line_count": len(text.splitlines()),
        "sha256": _sha256_bytes(data),
    }


def _source_snapshot() -> dict[str, object]:
    paths = sorted(FRONTEND_SOURCE.rglob("*"))
    paths = [path for path in paths if path.is_file()]
    paths.extend(
        ROOT / path
        for path in (
            "frontend/package.json",
            "frontend/pnpm-lock.yaml",
            "src/style_rotation/api/actor_context.py",
            "src/style_rotation/api/app.py",
            "src/style_rotation/api/experiment_results.py",
            "src/style_rotation/api/experiment_tasks.py",
            "src/style_rotation/api/schemas.py",
        )
    )
    records = [_file_record(path) for path in sorted(set(paths))]
    digest_input = "\n".join(
        f"{item['path']}\0{item['sha256']}\0{item['byte_count']}" for item in records
    ).encode()
    return {
        "aggregate_sha256": _sha256_bytes(digest_input),
        "file_count": len(records),
        "byte_count": sum(cast(int, item["byte_count"]) for item in records),
        "line_count": sum(cast(int, item["line_count"]) for item in records),
        "files": records,
    }


def _dist_snapshot() -> dict[str, object]:
    records: list[dict[str, object]] = []
    for path in sorted(FRONTEND_DIST.rglob("*")):
        if not path.is_file():
            continue
        data = path.read_bytes()
        records.append(
            {
                "path": _relative(path),
                "byte_count": len(data),
                "gzip_byte_count": len(gzip.compress(data, compresslevel=9, mtime=0)),
                "sha256": _sha256_bytes(data),
            }
        )
    return {
        "build_directory_exists": FRONTEND_DIST.exists(),
        "artifact_count": len(records),
        "byte_count": sum(cast(int, item["byte_count"]) for item in records),
        "gzip_byte_count": sum(
            cast(int, item["gzip_byte_count"]) for item in records
        ),
        "artifacts": records,
    }


def _git_head() -> str:
    completed = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _frontend_test_snapshot() -> dict[str, object]:
    test_paths = sorted(FRONTEND_SOURCE.rglob("*.test.ts")) + sorted(
        FRONTEND_SOURCE.rglob("*.test.tsx")
    )
    pattern = re.compile(r"\b(?:it|test)\s*\(")
    records = []
    for path in test_paths:
        source = path.read_text(encoding="utf-8")
        records.append(
            {
                "path": _relative(path),
                "test_case_count": len(pattern.findall(source)),
                "sha256": _sha256(path),
            }
        )
    mounted_library_imports = sum(
        "@testing-library/react" in path.read_text(encoding="utf-8") for path in test_paths
    )
    return {
        "file_count": len(records),
        "test_case_count": sum(
            cast(int, item["test_case_count"]) for item in records
        ),
        "mounted_component_test_file_count": mounted_library_imports,
        "files": records,
    }


def _frontend_debt_snapshot() -> dict[str, object]:
    client_source = (FRONTEND_SOURCE / "api" / "client.ts").read_text(encoding="utf-8")
    css_source = (FRONTEND_SOURCE / "styles.css").read_text(encoding="utf-8")
    session_source = (FRONTEND_SOURCE / "experiment" / "session.ts").read_text(
        encoding="utf-8"
    )
    experiment_page = (FRONTEND_SOURCE / "pages" / "ExperimentsPage.tsx").read_text(
        encoding="utf-8"
    )
    return {
        "manual_research_contract_interfaces": [
            name for name in MANUAL_RESEARCH_INTERFACES if f"interface {name}" in client_source
        ],
        "hard_coded_factor_page_limit_200": 'limit: "200"' in client_source,
        "single_scalar_current_task_storage": (
            "CURRENT_EXPERIMENT_TASK_KEY" in session_source
            and "setItem(CURRENT_EXPERIMENT_TASK_KEY, taskId)" in session_source
        ),
        "one_second_full_task_poll": (
            "refetchInterval" in experiment_page and "1_000" in experiment_page
        ),
        "stale_css_markers_present": [
            marker for marker in STALE_CSS_MARKERS if marker in css_source
        ],
        "styles": _file_record(FRONTEND_SOURCE / "styles.css"),
        "translations": _file_record(FRONTEND_SOURCE / "i18n.ts"),
        "research_workspace": _file_record(
            FRONTEND_SOURCE / "pages" / "ResearchWorkspacePage.tsx"
        ),
    }


def _openapi_snapshot(openapi: dict[str, Any]) -> dict[str, object]:
    paths = openapi.get("paths", {})
    operations = sorted(
        f"{method.upper()} {path}"
        for path, path_item in paths.items()
        for method in path_item
        if method in HTTP_METHODS
    )
    schemas = openapi.get("components", {}).get("schemas", {})
    method_schema = schemas.get("CurrentResearchMethodCatalogResponse", {})
    methods_property = method_schema.get("properties", {}).get("methods", {})
    canonical = json.dumps(openapi, sort_keys=True, separators=(",", ":")).encode()
    generated_path = FRONTEND_SOURCE / "api" / "openapi.generated.json"
    generated = json.loads(generated_path.read_text(encoding="utf-8"))
    generated_canonical = json.dumps(
        generated, sort_keys=True, separators=(",", ":")
    ).encode()
    return {
        "path_count": len(paths),
        "operation_count": len(operations),
        "schema_count": len(schemas),
        "canonical_sha256": _sha256_bytes(canonical),
        "generated_json_sha256": _sha256(generated_path),
        "generated_json_canonical_sha256": _sha256_bytes(generated_canonical),
        "runtime_matches_generated_json": canonical == generated_canonical,
        "operations": operations,
        "research_methods_schema_is_untyped_map": (
            methods_property.get("type") == "object"
            and methods_property.get("additionalProperties") is True
        ),
    }


def _http_snapshot(client: TestClient) -> list[dict[str, object]]:
    records = []
    for endpoint in MEASURED_ENDPOINTS:
        started = perf_counter()
        response = client.get(endpoint)
        elapsed_ms = (perf_counter() - started) * 1000.0
        records.append(
            {
                "endpoint": endpoint,
                "status_code": response.status_code,
                "byte_count": len(response.content),
                "content_type": response.headers.get("content-type"),
                "elapsed_milliseconds": round(elapsed_ms, 3),
            }
        )
    return records


def _baseline_defects() -> list[dict[str, str]]:
    return [
        {
            "defect_key": "experiment_progress_loses_canonical_owner",
            "severity": "release_blocking",
            "evidence": (
                "One scalar task id plus split draft/task/query state; no mounted route or "
                "refresh coverage."
            ),
            "must_be_closed_by": "WP6.2",
        },
        {
            "defect_key": "experiment_launch_skips_window_confirmation",
            "severity": "release_blocking",
            "evidence": (
                "Launch chooses the default or first legal window and submits without a user "
                "selection step."
            ),
            "must_be_closed_by": "WP6.3",
        },
        {
            "defect_key": "frontend_and_openapi_contracts_drift",
            "severity": "release_blocking",
            "evidence": (
                "research-methods is an untyped OpenAPI map and six matching interfaces are "
                "handwritten in client.ts."
            ),
            "must_be_closed_by": "WP6.1",
        },
        {
            "defect_key": "task_poll_retransfers_full_history",
            "severity": "performance",
            "evidence": (
                "The page polls each second while the only status response includes attempts, "
                "diagnostics, events and branch failures."
            ),
            "must_be_closed_by": "WP6.2",
        },
        {
            "defect_key": "catalog_flow_is_capped_and_overfetches",
            "severity": "correctness_and_performance",
            "evidence": (
                "Factor requests hard-code limit=200 and workspace routes eagerly fetch asset "
                "factors, context factors and research methods."
            ),
            "must_be_closed_by": "WP6.4",
        },
        {
            "defect_key": "result_path_can_hide_risk_extrema",
            "severity": "correctness",
            "evidence": (
                "Uniform result-series sampling does not guarantee preservation of NAV peaks "
                "or drawdown troughs."
            ),
            "must_be_closed_by": "WP6.5",
        },
        {
            "defect_key": "error_contract_is_unstable_and_uncorrelated",
            "severity": "operability",
            "evidence": (
                "Several error classes expose exception text or collapse to invalid_request "
                "and no request id is returned."
            ),
            "must_be_closed_by": "WP6.1",
        },
        {
            "defect_key": "maintenance_blocks_task_cleanup",
            "severity": "operability",
            "evidence": "The same mutation gate blocks compile, submit, retry, cancel and release.",
            "must_be_closed_by": "WP6.2",
        },
        {
            "defect_key": "static_favicon_route_returns_server_error",
            "severity": "quality",
            "evidence": (
                "The route is registered from dist existence, but the built dist has no favicon."
            ),
            "must_be_closed_by": "WP6.1",
        },
        {
            "defect_key": "frontend_has_no_mounted_flow_coverage",
            "severity": "quality",
            "evidence": "Existing frontend tests cover pure draft and session helpers only.",
            "must_be_closed_by": "WP6.6",
        },
        {
            "defect_key": "frontend_contains_retired_ui_assets_and_copy",
            "severity": "maintainability",
            "evidence": (
                "The stylesheet and translation catalog retain selectors and copy for removed "
                "ranking, compare and detail surfaces."
            ),
            "must_be_closed_by": "WP6.7",
        },
    ]


def audit() -> dict[str, object]:
    application = create_app()
    openapi = application.openapi()
    with TestClient(application, raise_server_exceptions=False) as client:
        http = _http_snapshot(client)
    return {
        "schema": "migratory_bird.wp6_api_frontend_baseline.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP6.0",
        "status": "frozen",
        "measurement_status": "observed_not_inferred",
        "frozen_at": datetime.now(UTC).isoformat(),
        "source": {
            "git_head": _git_head(),
            "working_tree_note": (
                "WP5 is intentionally present as uncommitted predecessor work; source_snapshot "
                "binds the exact API/frontend bytes audited by WP6.0."
            ),
            "source_snapshot": _source_snapshot(),
            "acceptance_cases_path": _relative(ACCEPTANCE_CASES),
            "acceptance_cases_sha256": _sha256(ACCEPTANCE_CASES),
        },
        "api": {
            "openapi": _openapi_snapshot(openapi),
            "observed_get_responses": http,
            "response_timing_policy": (
                "Single local observations describe this baseline only and are not a release "
                "latency promise; payload bytes and status codes are deterministic comparison "
                "evidence."
            ),
        },
        "frontend": {
            "source_tests": _frontend_test_snapshot(),
            "production_build": _dist_snapshot(),
            "debt": _frontend_debt_snapshot(),
        },
        "baseline_defects": _baseline_defects(),
        "acceptance_policy": {
            "correctness_cases": "mandatory_no_waiver_for_visual_or_performance_improvement",
            "case_inventory_rule": (
                "append_only_until_wp6_7_every_case_bound_to_executable_evidence"
            ),
            "contract_rule": (
                "openapi_generated_types_are_the_only_frontend_server_contract_source"
            ),
            "session_rule": (
                "one_versioned_canonical_browser_session_owner_with_explicit_migration"
            ),
            "performance_comparison": {
                "catalog_payload_rule": (
                    "initial research workspace payload bytes must materially decrease or any "
                    "non-decrease must be justified by required visible information"
                ),
                "task_poll_rule": "unchanged polls must not transfer full task history",
                "bundle_regression_limit_fraction": 0.10,
                "bundle_rule": (
                    "production JS and CSS gzip bytes may not grow by more than ten percent "
                    "without an itemized and accepted reason"
                ),
            },
            "product_boundary": (
                "Product operations stay explicit and fail-closed; WP6 does not implement them."
            ),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Freeze the MigratoryBird v0.24 WP6 API/frontend baseline"
    )
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace an existing baseline intentionally (for WP6.0 authoring only).",
    )
    args = parser.parse_args()
    output = args.output.resolve()
    if output.exists() and not args.overwrite:
        raise RuntimeError(
            f"Frozen WP6.0 baseline already exists: {_relative(output)}; refusing to overwrite"
        )
    report = audit()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {_relative(output)} sha256={_sha256(output)}")


if __name__ == "__main__":
    main()
