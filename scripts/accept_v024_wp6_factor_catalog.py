from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient

from style_rotation.api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ROOT / "tests" / "fixtures" / "v024" / "wp6_api_frontend_acceptance_cases.v0.24.json"
)
BASELINE = ROOT / "reports" / "v0.24" / "wp6-api-frontend-baseline.v0.24.json"
OPENAPI = ROOT / "frontend" / "src" / "api" / "openapi.generated.json"
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp6-4-research-catalog.v0.24.json"
FRONTEND_SOURCE = ROOT / "frontend" / "src"

CASE_EVIDENCE = {
    "factor_catalog_pagination_reaches_every_definition": (
        "tests/unit/test_v024_wp6_factor_catalog.py::"
        "test_factor_catalog_pagination_reaches_every_definition; "
        "frontend/src/test/FactorCatalogFlow.test.tsx::"
        "mounted Factor catalog reaches every unique definition across pages"
    ),
}

ADDITIONAL_EVIDENCE = (
    "tests/unit/test_v024_wp6_factor_catalog.py::"
    "test_factor_selection_resolution_is_ordered_exact_and_asset_aware",
    "tests/unit/test_v024_wp6_factor_catalog.py::"
    "test_factor_catalog_server_search_and_namespace_filters_compose",
    "frontend/src/test/FactorCatalogFlow.test.tsx::"
    "Asset Pool route does not eagerly fetch method or Factor catalogs",
)

BOUND_SOURCES = (
    FRONTEND_SOURCE / "api" / "client.ts",
    FRONTEND_SOURCE / "pages" / "ResearchWorkspacePage.tsx",
    FRONTEND_SOURCE / "research" / "FactorCatalog.tsx",
    FRONTEND_SOURCE / "test" / "FactorCatalogFlow.test.tsx",
    ROOT / "src" / "style_rotation" / "api" / "app.py",
    ROOT / "src" / "style_rotation" / "factor" / "library_api.py",
    ROOT / "tests" / "unit" / "test_v024_wp6_factor_catalog.py",
)


class _Reader:
    def database_revision(self) -> str:
        return "v024-wp6-factor-catalog-acceptance"


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"Expected a JSON object: {path}")
    return value


def _relative(path: Path) -> str:
    return str(path.relative_to(ROOT)).replace("\\", "/")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _node() -> str:
    executable = shutil.which("node")
    if executable is None:
        raise RuntimeError("Node.js is required for WP6.4 acceptance")
    return executable


def _run(command: list[str]) -> str:
    completed = subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise RuntimeError(f"WP6.4 gate failed: {' '.join(command)}\n{output}")
    return output


def _baseline_factor_bytes() -> int:
    baseline = _load(BASELINE)
    responses = baseline["api"]["observed_get_responses"]
    item = next(
        response
        for response in responses
        if response["endpoint"].startswith(
            "/api/v2/current/factor-library?asset_type=stock"
        )
    )
    return int(item["byte_count"])


def _catalog_snapshot() -> dict[str, object]:
    app = create_app()
    with TestClient(app) as client:
        methods = client.get(
            "/api/v2/current/research-methods",
            params={"activation_channel": "research_us_stock_sp500_historical"},
        )
        page = client.get(
            "/api/v2/current/factor-library",
            params={
                "asset_type": "stock",
                "scope": "asset",
                "offset": 0,
                "limit": 40,
            },
        )
        context = client.get(
            "/api/v2/current/factor-library",
            params={
                "asset_type": "stock",
                "scope": "context",
                "offset": 0,
                "limit": 1,
            },
        )
        facets = client.get(
            "/api/v2/current/factor-library/facets",
            params={"asset_type": "stock"},
        )
        selected = client.post(
            "/api/v2/current/factor-selections/resolve",
            json={
                "asset_type": "stock",
                "definition_ids": ["core.total_return.w20"],
            },
        )
    for response in (methods, page, context, facets, selected):
        response.raise_for_status()
    page_payload = cast(dict[str, Any], page.json())
    context_payload = cast(dict[str, Any], context.json())
    baseline_bytes = _baseline_factor_bytes()
    initial_factor_route_bytes = sum(
        len(response.content) for response in (methods, page, facets, selected)
    )
    if initial_factor_route_bytes >= baseline_bytes:
        raise RuntimeError("Initial paged Factor route did not improve over one legacy fetch")
    return {
        "stock_asset_definition_count": int(page_payload["total_count"]),
        "stock_context_definition_count": int(context_payload["total_count"]),
        "page_size": int(page_payload["limit"]),
        "first_page_item_count": len(page_payload["items"]),
        "baseline_single_factor_response_bytes": baseline_bytes,
        "initial_factor_route_catalog_bytes": initial_factor_route_bytes,
        "reduction_percent": round(
            (baseline_bytes - initial_factor_route_bytes) / baseline_bytes * 100.0,
            3,
        ),
        "selected_resolution_bytes": len(selected.content),
    }


def _assert_source_boundaries() -> None:
    client = (FRONTEND_SOURCE / "api" / "client.ts").read_text(encoding="utf-8")
    workspace = (FRONTEND_SOURCE / "pages" / "ResearchWorkspacePage.tsx").read_text(
        encoding="utf-8"
    )
    catalog = (FRONTEND_SOURCE / "research" / "FactorCatalog.tsx").read_text(
        encoding="utf-8"
    )
    if "allFactors" in client or 'limit: "200"' in client:
        raise RuntimeError("Legacy fake-all Factor request remains")
    if "useInfiniteQuery" not in catalog or "getNextPageParam" not in catalog:
        raise RuntimeError("Factor UI is not driven by explicit server pagination")
    if "resolveFactorSelection" not in workspace:
        raise RuntimeError("Workspace still requires a full catalog to validate selected Factors")


def run_acceptance() -> dict[str, object]:
    fixture = _load(CASES)
    owned = {
        str(item["case_key"])
        for item in fixture["cases"]
        if item["owner"] == "WP6.4"
    }
    if owned != set(CASE_EVIDENCE):
        raise RuntimeError("WP6.4 does not bind every frozen acceptance case")

    pytest_output = _run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/unit/test_v024_wp6_factor_catalog.py",
            "tests/unit/test_v024_wp6_api_contract.py",
            "-q",
        ]
    )
    node = _node()
    vitest_output = _run(
        [node, "frontend/node_modules/vitest/vitest.mjs", "run", "--root", "frontend"]
    )
    _run(
        [
            node,
            "frontend/node_modules/typescript/bin/tsc",
            "-b",
            "frontend/tsconfig.json",
            "--pretty",
            "false",
        ]
    )
    _run([node, "frontend/node_modules/eslint/bin/eslint.js", "frontend/src"])
    build_output = _run(
        [node, "frontend/node_modules/vite/bin/vite.js", "build", "frontend"]
    )
    runtime_openapi = create_app(_Reader()).openapi()
    if runtime_openapi != _load(OPENAPI):
        raise RuntimeError("Generated OpenAPI differs from the current runtime contract")
    _assert_source_boundaries()
    catalog = _catalog_snapshot()

    return {
        "schema": "migratory_bird.wp6_4_research_catalog_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP6.4",
        "status": "passed",
        "accepted_at": datetime.now(UTC).isoformat(),
        "frozen_cases": {
            "fixture": _relative(CASES),
            "fixture_sha256": _sha256(CASES),
            "case_evidence": CASE_EVIDENCE,
            "additional_evidence": list(ADDITIONAL_EVIDENCE),
        },
        "catalog": catalog,
        "request_policy": {
            "asset_pool_route": "asset_pools_only",
            "factor_route": "selected_resolution_plus_facets_plus_current_page",
            "other_research_routes": "selected_resolution_plus_required_method_catalog",
            "selected_factor_validation": "ordered_exact_batch_max_256",
            "off_page_selection_preserved": True,
        },
        "source_sha256": {
            _relative(path): _sha256(path) for path in BOUND_SOURCES
        },
        "verification": {
            "pytest": pytest_output,
            "vitest": vitest_output,
            "typescript": "passed",
            "eslint": "passed",
            "production_build": build_output,
            "openapi_sha256": _sha256(OPENAPI),
        },
        "acceptance_gates": {
            "all_owned_frozen_cases_are_bound_and_pass": True,
            "every_factor_is_reachable_across_pages": True,
            "page_boundaries_have_no_duplicates": True,
            "search_namespace_and_scope_filters_are_server_owned": True,
            "selected_factors_do_not_depend_on_visible_page": True,
            "non_factor_route_overfetch_is_removed": True,
            "runtime_openapi_matches_generated_contract": True,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept MigratoryBird v0.24 WP6.4")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_acceptance()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {_relative(output)} sha256={_sha256(output)}")


if __name__ == "__main__":
    main()
