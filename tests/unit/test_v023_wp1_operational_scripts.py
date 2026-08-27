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
    source = (PROJECT_ROOT / "scripts/start-v022-services.ps1").read_text(
        encoding="utf-8"
    )

    conflict_check = source.index("$occupiedListener = Get-NetTCPConnection")
    service_launch = source.index("foreach ($name in $requiredServices)")
    readiness_deadline = source.index("$deadline = (Get-Date)")
    assert conflict_check < service_launch < readiness_deadline
    assert "already owned by PID" in source
