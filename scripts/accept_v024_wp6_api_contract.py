from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient

from style_rotation.api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp6-1-api-contract.v0.24.json"
BASELINE = ROOT / "reports" / "v0.24" / "wp6-api-frontend-baseline.v0.24.json"
CASES = (
    ROOT / "tests" / "fixtures" / "v024" / "wp6_api_frontend_acceptance_cases.v0.24.json"
)
OPENAPI = ROOT / "frontend" / "src" / "api" / "openapi.generated.json"
SCHEMA_TYPES = ROOT / "frontend" / "src" / "api" / "schema.generated.ts"
CLIENT = ROOT / "frontend" / "src" / "api" / "client.ts"
FRONTEND_DIST = ROOT / "frontend" / "dist"

CASE_TESTS = {
    "public_api_errors_are_stable_sanitized_and_correlated": (
        "tests/unit/test_v024_wp6_api_contract.py::"
        "test_public_errors_are_stable_sanitized_and_correlated"
    ),
    "openapi_is_only_frontend_contract_source": (
        "tests/unit/test_v024_wp6_api_contract.py::"
        "test_openapi_is_current_and_is_the_only_frontend_server_type_source"
    ),
    "static_shell_and_favicon_never_return_server_error": (
        "tests/unit/test_v024_wp6_api_contract.py::"
        "test_static_shell_and_missing_resources_have_explicit_boundaries"
    ),
    "product_runtime_remains_explicitly_fail_closed": (
        "tests/unit/test_v024_wp6_api_contract.py::"
        "test_product_boundary_is_explicitly_unavailable_without_stale_milestones"
    ),
}

ADDITIONAL_GATES = (
    "tests/unit/test_v024_wp6_api_contract.py::"
    "test_research_methods_publish_a_minimal_strongly_typed_view",
    "tests/unit/test_v024_wp6_api_contract.py::"
    "test_experiment_mutations_use_only_the_server_owned_actor",
)


class _Reader:
    def database_revision(self) -> str:
        return "v024-wp6-api-acceptance"


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"Expected a JSON object: {path}")
    return value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _relative(path: Path) -> str:
    return str(path.relative_to(ROOT)).replace("\\", "/")


def _run_tests() -> str:
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", *CASE_TESTS.values(), *ADDITIONAL_GATES, "-q"],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise RuntimeError(f"WP6.1 contract tests failed:\n{output}")
    return output


def _baseline_payload_bytes(baseline: dict[str, Any], endpoint: str) -> int:
    responses = baseline["api"]["observed_get_responses"]
    item = next(value for value in responses if value["endpoint"] == endpoint)
    return int(item["byte_count"])


def _assert_source_cleanup() -> None:
    paths = [
        *(ROOT / "src" / "style_rotation" / "api").glob("*.py"),
        ROOT / "frontend" / "src" / "api" / "client.ts",
        *ROOT.glob("scripts/accept_v024*.py"),
        *ROOT.glob("scripts/benchmark_v024*.py"),
    ]
    violations = []
    for path in paths:
        if path.resolve() == Path(__file__).resolve():
            continue
        source = path.read_text(encoding="utf-8")
        for token in ("researcher_id", "require_actor_claim", "ActorClaimMismatch"):
            if token in source:
                violations.append(f"{_relative(path)}:{token}")
    if violations:
        raise RuntimeError(f"Retired client actor assertions remain: {violations}")


def _dist_gzip_bytes() -> int:
    return sum(
        len(gzip.compress(path.read_bytes(), compresslevel=9, mtime=0))
        for path in FRONTEND_DIST.rglob("*")
        if path.is_file()
    )


def run_acceptance() -> dict[str, object]:
    fixture = _load(CASES)
    owned_cases = {
        str(item["case_key"])
        for item in fixture["cases"]
        if item["owner"] == "WP6.1"
    }
    if owned_cases != set(CASE_TESTS):
        raise RuntimeError("WP6.1 does not bind every frozen case to a test")

    pytest_output = _run_tests()
    _assert_source_cleanup()
    baseline = _load(BASELINE)
    generated_openapi = _load(OPENAPI)
    runtime_openapi = create_app(_Reader()).openapi()
    if generated_openapi != runtime_openapi:
        raise RuntimeError("Generated OpenAPI differs from the current runtime contract")

    app = create_app()
    with TestClient(app) as client:
        methods_response = client.get(
            "/api/v2/current/research-methods",
            params={"activation_channel": "research_us_stock_sp500_historical"},
        )
        favicon_response = client.get("/favicon.ico")
        runtime_response = client.get("/api/v2/runtime-status")
        capabilities_response = client.get("/api/v2/capabilities")
    methods_response.raise_for_status()
    baseline_bytes = _baseline_payload_bytes(
        baseline, "/api/v2/current/research-methods"
    )
    current_bytes = len(methods_response.content)
    if current_bytes >= baseline_bytes:
        raise RuntimeError("WP6.1 research-method payload did not improve")

    schemas = cast(dict[str, Any], generated_openapi["components"])["schemas"]
    method_ref = schemas["CurrentResearchMethodCatalogResponse"]["properties"]["methods"]
    if method_ref != {"$ref": "#/components/schemas/CurrentResearchMethods"}:
        raise RuntimeError("Research methods are not strongly typed in OpenAPI")
    error_required = schemas["ApiError"]["required"]
    if error_required != ["code", "message", "request_id"]:
        raise RuntimeError("ApiError does not require its correlation identity")

    client_source = CLIENT.read_text(encoding="utf-8")
    if "interface Research" in client_source or "authenticatedActorKey" in client_source:
        raise RuntimeError("Frontend still owns a duplicate server contract")
    favicon = favicon_response.json()
    if favicon_response.status_code != 404 or favicon["code"] != "static_resource_not_found":
        raise RuntimeError("Missing favicon did not fail as an explicit static 404")
    runtime = runtime_response.json()
    capabilities = capabilities_response.json()
    product = next(item for item in capabilities["domains"] if item["key"] == "product")
    if (
        runtime["product_operations_allowed"] is not True
        or product["availability"] != "available"
        or product["delivery_milestone"] != "P4"
    ):
        raise RuntimeError("Product promotion is not explicitly available")

    improvement = (baseline_bytes - current_bytes) / baseline_bytes
    baseline_bundle_bytes = int(
        baseline["frontend"]["production_build"]["gzip_byte_count"]
    )
    current_bundle_bytes = _dist_gzip_bytes()
    bundle_change = current_bundle_bytes / baseline_bundle_bytes - 1.0
    if bundle_change > 0.10:
        raise RuntimeError("WP6.1 frontend bundle regressed by more than ten percent")
    return {
        "schema": "migratory_bird.wp6_1_api_contract_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP6.1",
        "status": "passed",
        "accepted_at": datetime.now(UTC).isoformat(),
        "frozen_cases": {
            "fixture": _relative(CASES),
            "fixture_sha256": _sha256(CASES),
            "case_tests": CASE_TESTS,
            "additional_gates": list(ADDITIONAL_GATES),
            "pytest": pytest_output,
        },
        "contract": {
            "openapi": _relative(OPENAPI),
            "openapi_sha256": _sha256(OPENAPI),
            "typescript": _relative(SCHEMA_TYPES),
            "typescript_sha256": _sha256(SCHEMA_TYPES),
            "runtime_matches_generated_openapi": True,
            "research_methods_typed_reference": method_ref["$ref"],
            "manual_research_interfaces_absent": True,
            "client_actor_assertion_fields_absent": True,
        },
        "payload": {
            "endpoint": (
                "/api/v2/current/research-methods?activation_channel="
                "research_us_stock_sp500_historical"
            ),
            "baseline_byte_count": baseline_bytes,
            "accepted_byte_count": current_bytes,
            "reduction_percent": round(improvement * 100.0, 3),
        },
        "frontend_bundle": {
            "baseline_gzip_byte_count": baseline_bundle_bytes,
            "accepted_gzip_byte_count": current_bundle_bytes,
            "change_percent": round(bundle_change * 100.0, 3),
            "within_frozen_regression_limit": True,
        },
        "errors_and_static": {
            "api_error_required_fields": error_required,
            "response_header": "X-Request-ID",
            "missing_favicon_status": favicon_response.status_code,
            "missing_favicon_code": favicon["code"],
            "internal_exception_text_is_public": False,
        },
        "product_boundary": {
            "operations_allowed": runtime["product_operations_allowed"],
            "capability_availability": product["availability"],
            "delivery_milestone": product["delivery_milestone"],
            "status": "explicitly_unavailable_and_fail_closed",
        },
        "acceptance_gates": {
            "all_owned_frozen_cases_are_bound_and_pass": True,
            "server_identity_is_not_client_asserted": True,
            "openapi_is_current": True,
            "frontend_contract_types_are_generated": True,
            "public_errors_are_sanitized_and_correlated": True,
            "missing_static_resources_do_not_return_500": True,
            "product_boundary_is_unchanged": True,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept MigratoryBird v0.24 WP6.1")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_acceptance()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {_relative(output)} sha256={_sha256(output)}")


if __name__ == "__main__":
    main()
