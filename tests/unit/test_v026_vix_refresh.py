from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from style_rotation.data.refresh.production_current import (
    ProductionCurrentRefreshCommand,
    ProductionCurrentRefreshError,
)


def test_prepared_vix_is_readable_by_the_frozen_factor_subject(tmp_path):
    import hashlib
    from datetime import date
    from runpy import run_path

    from style_rotation.data.providers.cboe import VIX_HISTORY_URL
    from style_rotation.data.revision.contracts import load_dataset_revision_manifest
    from style_rotation.data.revision.reader import DatasetReadRequest, plan_dataset_revision_read

    prepare = run_path(
        str(Path(__file__).resolve().parents[2] / "scripts/prepare_v026_vix_reference.py")
    )["prepare"]

    raw = tmp_path / "source.csv"
    payload = b"DATE,OPEN,HIGH,LOW,CLOSE\n03/06/2026,20,23,19,22\n03/09/2026,21,24,20,23\n"
    raw.write_bytes(payload)
    raw.with_suffix(".json").write_text(
        json.dumps(
            {
                "url": VIX_HISTORY_URL,
                "sha256": hashlib.sha256(payload).hexdigest(),
                "fetched_at": "2026-03-11T00:00:00+00:00",
                "byte_count": len(payload),
            }
        ),
        encoding="utf-8",
    )
    output = tmp_path / "package"
    result = prepare(raw, start=date(2026, 3, 6), end=date(2026, 3, 9), output=output)
    manifest = load_dataset_revision_manifest(
        output / "manifests" / (result["revision_fingerprint"] + ".json")
    )
    plan = plan_dataset_revision_read(manifest, DatasetReadRequest(subject_keys=("vix_daily",)))
    assert plan.partition_keys
    assert result["binding_recipe"]["series_key"] == "vix_daily"


@pytest.mark.parametrize("reference_ok", [True, False])
def test_vix_refresh_is_required_after_stock_refresh(monkeypatch, tmp_path, reference_ok):
    calls = []

    def run(command, **kwargs):
        assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"
        assert kwargs["errors"] == "replace"
        if "--lane" in command:
            lane = command[command.index("--lane") + 1]
            calls.append(lane)
            payload = {
                "status": "already_current",
                "activation_channel": (
                    "production_us_etf_exact20"
                    if lane == "us_etf_exact20"
                    else "production_us_stock_sp500_current"
                ),
                "target_session": "2026-09-17",
                "head_generation": 2,
                "network_request_count": 0,
            }
        else:
            calls.append("vix")
            assert command[command.index("--required-end") + 1] == "2026-09-17"
            assert Path(command[command.index("--data-root") + 1]) == tmp_path
            payload = {
                "status": "production_vix_current",
                "target_session": "2026-09-17",
                "head_generation": 3,
            }
            if not reference_ok:
                return subprocess.CompletedProcess(command, 1, stdout="", stderr="unavailable")
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    refresh = ProductionCurrentRefreshCommand(
        Path.cwd(),
        "postgresql://not-used",
        tmp_path / "production-current",
        refresh_vix_reference=True,
    )
    if reference_ok:
        result = refresh.ensure_current("production_us_stock_sp500_current")
        assert result.target_session == "2026-09-17"
        assert result.head_generation == 3
    else:
        with pytest.raises(ProductionCurrentRefreshError, match="production_vix_refresh_failed"):
            refresh.ensure_current("production_us_stock_sp500_current")
    assert calls == ["us_etf_exact20", "us_stock_sp500", "vix"]
