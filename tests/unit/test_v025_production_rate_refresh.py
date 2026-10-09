import json
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from refresh_v024_production_asset_pool import (
    _assess_shared_production_rate,
    _refresh_shared_rate_if_stale,
)


def test_current_shared_rate_is_reused_without_network(monkeypatch):
    run = Mock()
    monkeypatch.setattr("refresh_v024_production_asset_pool.subprocess.run", run)
    binding = {"coverage_end": date(2026, 9, 14)}
    assert _refresh_shared_rate_if_stale(
        binding, target_session=date(2026, 9, 15), database_url="fixture",
        object_root=Path("fixture"), contract_path=Path("contract.json"),
    ) is binding
    run.assert_not_called()


def test_stale_rate_refresh_does_not_rebind_research_heads(monkeypatch):
    revision, quality = uuid4(), uuid4()
    payload = dict(status="published", dataset_revision_id=str(revision),
                   quality_assessment_id=str(quality), revision_fingerprint="a" * 64,
                   coverage_start="1981-09-01", coverage_end="2026-09-14")
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps(payload)))
    monkeypatch.setattr("refresh_v024_production_asset_pool.subprocess.run", run)
    binding = {"coverage_end": date(2026, 6, 30)}
    refreshed = _refresh_shared_rate_if_stale(
        binding, target_session=date(2026, 9, 15), database_url="fixture",
        object_root=Path("fixture"), contract_path=Path("contract.json"),
    )
    assert "--dataset-only" in run.call_args.args[0]
    command = run.call_args.args[0]
    assert command[command.index("--data-root") + 1] == str(Path("fixture").parent)
    assert binding == {"coverage_end": date(2026, 6, 30)}
    assert refreshed["dataset_revision_id"] == revision
    assert refreshed["coverage_end"] == date(2026, 9, 14)


def test_failed_rate_acquisition_cannot_be_used(monkeypatch):
    monkeypatch.setattr("refresh_v024_production_asset_pool.subprocess.run",
                        Mock(return_value=SimpleNamespace(returncode=1, stdout="")))
    with pytest.raises(ValueError, match="production_reference_rate_refresh_failed"):
        _refresh_shared_rate_if_stale(
            {"coverage_end": date(2026, 6, 30)}, target_session=date(2026, 9, 15),
            database_url="fixture", object_root=Path("fixture"), contract_path=Path("contract"),
        )


def test_stale_rate_quality_gate_is_still_enforced():
    repo = Mock()
    with pytest.raises(ValueError, match="revision is stale"):
        _assess_shared_production_rate(
            repo, {"coverage_end": date(2026, 6, 30), "dataset_revision_id": uuid4(),
                   "quality_assessment_id": uuid4()},
            target_session=date(2026, 9, 15), assessed_at=datetime.now(UTC),
        )
    assert repo.record_dataset_assessment.call_args.args[0].admission_status == "blocked"
