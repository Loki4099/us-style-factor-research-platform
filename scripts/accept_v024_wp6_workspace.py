from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ROOT / "tests" / "fixtures" / "v024" / "wp6_api_frontend_acceptance_cases.v0.24.json"
)
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp6-3-frontend-state-routing.v0.24.json"
FRONTEND_SOURCE = ROOT / "frontend" / "src"
ROUTES = FRONTEND_SOURCE / "research" / "routes.ts"
STATE_MACHINE = FRONTEND_SOURCE / "research" / "workspaceState.ts"
WORKSPACE_PAGE = FRONTEND_SOURCE / "pages" / "ResearchWorkspacePage.tsx"
BOUND_SOURCES = (
    FRONTEND_SOURCE / "App.tsx",
    FRONTEND_SOURCE / "experiment" / "draft.ts",
    FRONTEND_SOURCE / "pages" / "ResearchWorkspacePage.tsx",
    FRONTEND_SOURCE / "research" / "ResearchWorkspaceContext.tsx",
    ROUTES,
    STATE_MACHINE,
    FRONTEND_SOURCE / "test" / "CurrentExperimentDraft.test.ts",
    FRONTEND_SOURCE / "test" / "ResearchLaunchFlow.test.tsx",
    FRONTEND_SOURCE / "test" / "ResearchWorkspaceState.test.ts",
)

CASE_EVIDENCE = {
    "legal_window_is_explicitly_selected_before_submit": (
        "frontend/src/test/ResearchLaunchFlow.test.tsx::"
        "a legal window is rendered but compilation waits for explicit confirmation"
    ),
    "upstream_change_reconciles_downstream_selection": (
        "frontend/src/test/ResearchWorkspaceState.test.ts::"
        "an Asset Pool change preserves shared factors and clears incompatible downstream state; "
        "frontend/src/test/ResearchLaunchFlow.test.tsx::"
        "an incompatible Asset Pool change is reconciled across routes and blocks launch"
    ),
}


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
        raise RuntimeError("Node.js is required for WP6.3 acceptance")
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
        raise RuntimeError(f"WP6.3 gate failed: {' '.join(command)}\n{output}")
    return output


def _assert_source_boundaries() -> dict[str, object]:
    routes = ROUTES.read_text(encoding="utf-8")
    state_machine = STATE_MACHINE.read_text(encoding="utf-8")
    workspace_page = WORKSPACE_PAGE.read_text(encoding="utf-8")
    app = (FRONTEND_SOURCE / "App.tsx").read_text(encoding="utf-8")
    non_test_sources = [
        path
        for path in FRONTEND_SOURCE.rglob("*.ts*")
        if "test" not in path.parts
    ]
    arbitrary_patch_owners = [
        _relative(path)
        for path in non_test_sources
        if "workspace.update(" in path.read_text(encoding="utf-8")
    ]
    if arbitrary_patch_owners:
        raise RuntimeError(
            f"Legacy arbitrary workspace patch paths remain: {arbitrary_patch_owners}"
        )
    if "RESEARCH_WORKSPACE_ROUTES.map" not in app:
        raise RuntimeError("App routing does not consume the canonical research route table")
    if "RESEARCH_WORKSPACE_ROUTES.map" not in workspace_page:
        raise RuntimeError("Workspace navigation does not consume the canonical route table")
    expected_paths = {
        'path: "/research-context"',
        'path: "/factors"',
        'path: "/aggregation"',
        'path: "/strategy-configuration"',
        'path: "/experiment-launch"',
    }
    if any(routes.count(path) != 1 for path in expected_paths):
        raise RuntimeError("Canonical research route inventory is missing or duplicated")
    forbidden_launch_tokens = (
        "choices.find((item) => item.is_default)",
        "choices.find(is_default)",
        "choices[0]",
    )
    if any(token in workspace_page for token in forbidden_launch_tokens):
        raise RuntimeError("Experiment launch still auto-selects a server window")
    required_state_tokens = (
        "transitionResearchWorkspace",
        "reconcileResearchWorkspace",
        "validateResearchWorkspace",
        "ResearchWorkspaceAction",
    )
    if any(token not in state_machine for token in required_state_tokens):
        raise RuntimeError("Research workspace state machine is incomplete")
    return {
        "route_owner": _relative(ROUTES),
        "route_count": len(expected_paths),
        "app_and_navigation_share_route_owner": True,
        "arbitrary_workspace_patch_owners": arbitrary_patch_owners,
        "window_auto_selection_absent": True,
        "state_machine": _relative(STATE_MACHINE),
    }


def run_acceptance() -> dict[str, object]:
    fixture = _load(CASES)
    owned = {
        str(item["case_key"])
        for item in fixture["cases"]
        if item["owner"] == "WP6.3"
    }
    if owned != set(CASE_EVIDENCE):
        raise RuntimeError("WP6.3 does not bind every frozen acceptance case")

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
    source_boundaries = _assert_source_boundaries()

    return {
        "schema": "migratory_bird.wp6_3_frontend_state_routing_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "work_package": "WP6.3",
        "status": "passed",
        "accepted_at": datetime.now(UTC).isoformat(),
        "frozen_cases": {
            "fixture": _relative(CASES),
            "fixture_sha256": _sha256(CASES),
            "case_evidence": CASE_EVIDENCE,
        },
        "frontend_state": {
            **source_boundaries,
            "source_sha256": {
                _relative(path): _sha256(path) for path in BOUND_SOURCES
            },
            "upstream_reconciliation": "preserve_compatible_clear_incompatible_with_notice",
            "invalid_configuration_policy": "block_before_window_resolution",
            "draft_builder_policy": "independent_fail_closed_boundary",
        },
        "window_selection": {
            "authority": "server_returned_legal_choices",
            "confirmation": "explicit_researcher_selection",
            "compile_before_confirmation": False,
            "submitted_identity": "exact_confirmed_choice_id",
        },
        "verification": {
            "vitest": vitest_output,
            "typescript": "passed",
            "eslint": "passed",
            "production_build": build_output,
        },
        "acceptance_gates": {
            "all_owned_frozen_cases_are_bound_and_pass": True,
            "canonical_route_inventory_is_unique": True,
            "workspace_transitions_are_typed": True,
            "compatible_downstream_state_is_preserved": True,
            "incompatible_downstream_state_is_explained_and_cleared": True,
            "stale_configuration_cannot_resolve_or_submit_a_window": True,
            "window_selection_is_never_implicit": True,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Accept MigratoryBird v0.24 WP6.3")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_acceptance()
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {_relative(output)} sha256={_sha256(output)}")


if __name__ == "__main__":
    main()
