from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_wp1_acceptance_supports_direct_execution_and_writes_before_validation() -> None:
    source = (PROJECT_ROOT / "scripts/v023_run_wp1_golden_acceptance.py").read_text(
        encoding="utf-8"
    )

    assert 'if __package__ in {None, ""}' in source
    assert source.index("args.report_path.write_text") < source.index(
        "_validate_report(report)", source.index("def main()")
    )


def test_service_launcher_fails_fast_on_foreign_api_port_owner() -> None:
    source = (PROJECT_ROOT / "scripts/start-services.ps1").read_text(
        encoding="utf-8"
    )

    conflict_check = source.index("$occupiedListener = Get-NetTCPConnection")
    service_launch = source.index("foreach ($name in $requiredServices)")
    readiness_deadline = source.index("$deadline = (Get-Date)")
    assert conflict_check < service_launch < readiness_deadline
    assert "already owned by PID" in source


def test_current_launcher_uses_runtime_status_and_cleans_new_processes_on_timeout() -> None:
    source = (PROJECT_ROOT / "scripts/start-services.ps1").read_text(
        encoding="utf-8"
    )

    assert "/api/v2/runtime-status" in source
    assert "publish_current_runtime_catalog.py" in source
    assert "$runtimeStatus.research_editing_allowed -eq $true" in source
    assert "$newServiceNames += $name" in source
    assert 'if (-not $DisableProductWorker) { $requiredServices += "product-worker" }' in source
    assert "/api/v2/current/products/runtime/readiness" in source
    assert "foreach ($name in $newServiceNames)" in source
    assert "v0.22" not in source
    assert "v022" not in source.lower()


def test_current_runner_and_stopper_do_not_depend_on_legacy_release_overrides() -> None:
    runner = (PROJECT_ROOT / "scripts/run-service.ps1").read_text(encoding="utf-8")
    stopper = (PROJECT_ROOT / "scripts/stop-services.ps1").read_text(encoding="utf-8")

    assert "LOCAL_DEVELOPMENT_ENABLED" not in runner
    assert "v0.22" not in runner
    assert "v0.22" not in stopper
    assert '$suiteWorkerKey = "current-suite-worker-local"' in runner
    assert "|suite=" not in runner


def test_postgres_shared_memory_contract_is_explicit_and_precedes_migrations() -> None:
    compose = (PROJECT_ROOT / "compose.yaml").read_text(encoding="utf-8")
    green = (PROJECT_ROOT / "compose.green.yaml").read_text(encoding="utf-8")
    launcher = (PROJECT_ROOT / "scripts/start-services.ps1").read_text(
        encoding="utf-8"
    )
    preflight = (
        PROJECT_ROOT / "scripts/assert-postgres-container-contract.ps1"
    ).read_text(encoding="utf-8")

    assert compose.count('shm_size: "1gb"') == 2
    assert green.count('shm_size: "1gb"') == 1
    assert launcher.index("assert-postgres-container-contract.ps1") < launcher.index(
        "-m alembic upgrade head"
    )
    assert "1073741824" in preflight
    assert "HostConfig.ShmSize" in preflight
    assert "--force-recreate --wait" in preflight
    assert "down -v" not in preflight
    assert "docker volume rm" not in preflight
