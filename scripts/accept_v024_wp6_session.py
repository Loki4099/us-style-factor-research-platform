from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
CASES = ROOT / "tests" / "fixtures" / "v024" / "wp6_api_frontend_acceptance_cases.v0.24.json"
OPENAPI = ROOT / "frontend" / "src" / "api" / "openapi.generated.json"
SESSION_SOURCE = ROOT / "frontend" / "src" / "experiment" / "session.ts"
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp6-2-session-progress.v0.24.json"

CASE_EVIDENCE = {
    "route_round_trip_restores_same_running_task": (
        "frontend/src/test/ExperimentTaskRecovery.test.tsx::"
        "mounted navigation round trip restores the same advancing task"
    ),
    "browser_refresh_restores_same_running_task": (
        "frontend/src/test/ExperimentTaskRecovery.test.tsx::"
        "browser remount restores the session task without submitting another run"
    ),
    "new_submission_never_silently_orphans_prior_task": (
        "frontend/src/test/ExperimentSession.test.ts::"
        "a new submission preserves prior tasks and removing one preserves the rest"
    ),
    "stale_task_removal_preserves_other_session_tasks": (
        "frontend/src/test/ExperimentSession.test.ts::"
        "a new submission preserves prior tasks and removing one preserves the rest"
    ),
    "workspace_epoch_invalidates_incompatible_client_state": (
        "frontend/src/test/ExperimentSession.test.ts::"
        "workspace epoch invalidates an incompatible browser session"
    ),
    "maintenance_mode_allows_cancel_and_release_only": (
        "tests/unit/test_v024_experiment_task_api.py::"
        "test_maintenance_mode_allows_task_observation_cancel_and_release_only"
    ),
    "unchanged_task_poll_avoids_full_history_transfer": (
        "tests/unit/test_v024_experiment_task_api.py::"
        "test_current_experiment_task_api_exposes_ephemeral_task_lifecycle"
    ),
}


def _load(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError(f"Expected an object at {path}")
    return value


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _relative(path: Path) -> str:
    return str(path.relative_to(ROOT)).replace("\\", "/")


def _run(command: list[str]) -> str:
    completed = subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise RuntimeError(f"WP6.2 gate failed: {' '.join(command)}\n{output}")
    return output


def _node() -> str:
    executable = shutil.which("node")
    if executable is None:
        raise RuntimeError("Node.js is required for WP6.2 frontend acceptance")
    return executable


def _assert_openapi_split(openapi: dict[str, Any]) -> tuple[int, int]:
    components = cast(dict[str, Any], openapi["components"])
    schemas = cast(dict[str, Any], components["schemas"])
    summary = cast(dict[str, Any], schemas["CurrentExperimentTaskSummaryResponse"])
    detail = cast(dict[str, Any], schemas["CurrentExperimentTaskResponse"])
    summary_properties = cast(dict[str, Any], summary["properties"])
    detail_properties = cast(dict[str, Any], detail["properties"])
    forbidden = {"stage_diagnostics", "attempts", "events", "branch_failures"}
    if forbidden & set(summary_properties):
        raise RuntimeError("Polling summary still contains historical task collections")
    required_progress = {
        "revision",
        "current_stage",
        "current_stage_completed_units",
        "current_stage_total_units",
    }
    if not required_progress <= set(summary_properties):
        raise RuntimeError("Polling summary lost required revisioned progress")
    paths = cast(dict[str, Any], openapi["paths"])
    status_ref = paths["/api/v2/current/experiment-tasks/{task_id}"]["get"]["responses"][
        "200"
    ]["content"]["application/json"]["schema"]["$ref"]
    detail_ref = paths["/api/v2/current/experiment-tasks/{task_id}/detail"]["get"][
        "responses"
    ]["200"]["content"]["application/json"]["schema"]["$ref"]
    if not status_ref.endswith("/CurrentExperimentTaskSummaryResponse"):
        raise RuntimeError("Task status endpoint is not compact")
    if not detail_ref.endswith("/CurrentExperimentTaskResponse"):
        raise RuntimeError("Task detail endpoint does not expose the full audit")
    return len(summary_properties), len(detail_properties)


def run_acceptance() -> dict[str, object]:
    fixture = _load(CASES)
    owned = {
        str(item["case_key"])
        for item in fixture["cases"]
        if item["owner"] == "WP6.2"
    }
    if owned != set(CASE_EVIDENCE):
        raise RuntimeError("WP6.2 does not bind every frozen acceptance case")

    pytest_output = _run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/unit/test_v024_experiment_task_api.py::test_current_experiment_task_api_exposes_ephemeral_task_lifecycle",
            "tests/unit/test_v024_experiment_task_api.py::test_maintenance_mode_allows_task_observation_cancel_and_release_only",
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

    openapi = _load(OPENAPI)
    summary_fields, detail_fields = _assert_openapi_split(openapi)
    session_source = SESSION_SOURCE.read_text(encoding="utf-8")
    frontend_sources = [
        path
        for path in (ROOT / "frontend" / "src").rglob("*.ts*")
        if "test" not in path.parts
    ]
    other_session_owners = [
        _relative(path)
        for path in frontend_sources
        if path != SESSION_SOURCE and "sessionStorage" in path.read_text(encoding="utf-8")
    ]
    if other_session_owners:
        raise RuntimeError(f"Duplicate browser session owners remain: {other_session_owners}")
    if session_source.count("sessionStorage.setItem") != 1:
        raise RuntimeError("Canonical session owner must have exactly one storage write path")

    return {
        "schema": "migratory_bird.wp6_2_session_progress_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP6.2",
        "status": "passed",
        "accepted_at": datetime.now(UTC).isoformat(),
        "frozen_cases": {
            "fixture": _relative(CASES),
            "fixture_sha256": _sha256(CASES),
            "case_evidence": CASE_EVIDENCE,
        },
        "browser_session": {
            "owner": _relative(SESSION_SOURCE),
            "schema_version": 2,
            "workspace_epoch_bound": True,
            "multiple_task_summaries": True,
            "selective_task_removal": True,
            "duplicate_session_owners": other_session_owners,
        },
        "task_protocol": {
            "poll_endpoint": "GET /api/v2/current/experiment-tasks/{task_id}",
            "detail_endpoint": "GET /api/v2/current/experiment-tasks/{task_id}/detail",
            "conditional_header": "If-None-Match",
            "unchanged_status": 304,
            "summary_field_count": summary_fields,
            "detail_field_count": detail_fields,
        },
        "maintenance_policy": {
            "observe": "allowed",
            "cancel": "allowed",
            "release": "allowed",
            "compile": "blocked",
            "submit": "blocked",
            "retry": "blocked",
        },
        "verification": {
            "pytest": pytest_output,
            "vitest": vitest_output,
            "typescript": "passed",
            "eslint": "passed",
            "openapi_sha256": _sha256(OPENAPI),
        },
        "acceptance_gates": {
            "all_owned_frozen_cases_are_bound_and_pass": True,
            "route_and_refresh_restore_the_same_task": True,
            "new_submission_preserves_prior_tasks": True,
            "workspace_epoch_is_fail_closed": True,
            "unchanged_poll_transfers_no_body": True,
            "full_diagnostics_are_on_demand": True,
            "maintenance_cleanup_remains_available": True,
        },
    }


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Accept MigratoryBird v0.24 WP6.2")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_acceptance()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {_relative(output)} sha256={_sha256(output)}")


if __name__ == "__main__":
    main()
