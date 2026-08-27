from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

from style_rotation.v023.dataset_revision import publish_dataset_revision
from style_rotation.v023.dataset_revision_quality import assess_dataset_revision


def _manifest(tmp_path: Path, frame: pd.DataFrame):
    panel = frame.set_index(["asset_id", "session_date"])
    return publish_dataset_revision(
        object_root=tmp_path / "objects",
        manifest_root=tmp_path / "manifests",
        dataset_key="test",
        asset_domain="etf",
        frame=panel,
        generation_fingerprint="a" * 64,
        schema_fingerprint="b" * 64,
        cleaning_version_fingerprint="c" * 64,
        source_identity_by_asset={"spy": ("d" * 64,)},
    )


def test_revision_quality_blocks_bad_ohlc_and_reuses_unchanged_proof(tmp_path: Path) -> None:
    frame = pd.DataFrame(
        {
            "asset_id": ["spy", "spy"],
            "session_date": pd.to_datetime(["2026-01-02", "2026-01-05"]),
            "open_adj": [100.0, 101.0],
            "high_adj": [99.0, 102.0],
            "low_adj": [98.0, 100.0],
            "close_adj": [100.0, 101.5],
        }
    )
    manifest = _manifest(tmp_path, frame)
    report = assess_dataset_revision(
        manifest=manifest,
        frame=frame,
        expected_sessions=(date(2026, 1, 2), date(2026, 1, 5)),
        prior_partition_proofs={
            item.partition_key: item.payload_hash for item in manifest.partitions
        },
    )

    assert report.status == "blocked"
    assert report.blocker_count == 1
    assert report.checked_partition_count == 0
    assert report.reused_partition_proof_count == 1


def test_revision_quality_warns_for_missing_session_without_synthetic_fill(tmp_path: Path) -> None:
    frame = pd.DataFrame(
        {
            "asset_id": ["spy"],
            "session_date": pd.to_datetime(["2026-01-02"]),
            "open_adj": [100.0],
            "high_adj": [101.0],
            "low_adj": [99.0],
            "close_adj": [100.0],
        }
    )
    report = assess_dataset_revision(
        manifest=_manifest(tmp_path, frame),
        frame=frame,
        expected_sessions=(date(2026, 1, 2), date(2026, 1, 5)),
    )

    assert report.status == "warning"
    assert report.findings[0].reason_code == "missing_expected_session"
