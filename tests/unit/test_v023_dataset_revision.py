from __future__ import annotations

from pathlib import Path

import pandas as pd

from style_rotation.data.revision.contracts import (
    publish_dataset_revision,
    resolve_dataset_revision,
    revision_diff,
    stable_asset_buckets,
)


def _frame(end: str, *, revise_2025_a: bool = False) -> pd.DataFrame:
    sessions = pd.to_datetime(["2025-12-30", "2025-12-31", "2026-01-02"])
    sessions = sessions[sessions <= pd.Timestamp(end)]
    rows = []
    for asset in ("a", "b", "c"):
        for ordinal, session in enumerate(sessions):
            value = float(100 + ordinal)
            if revise_2025_a and asset == "a" and session.year == 2025:
                value += 1.0
            rows.append((asset, session, value))
    frame = pd.DataFrame(rows, columns=["asset_id", "session_date", "close_adj"])
    return frame.set_index(["asset_id", "session_date"])


def _publish(root: Path, frame: pd.DataFrame, generation: str, parent=None):
    return publish_dataset_revision(
        object_root=root / "objects",
        manifest_root=root / "manifests",
        dataset_key="test_daily",
        asset_domain="etf",
        frame=frame,
        generation_fingerprint=generation * 64,
        schema_fingerprint="e" * 64,
        cleaning_version_fingerprint="f" * 64,
        source_identity_by_asset={key: (key * 64,) for key in ("a", "b", "c")},
        maximum_assets_per_bucket=2,
        parent=parent,
    )


def test_revision_reuses_unchanged_year_objects_and_hard_slices_asof(tmp_path: Path) -> None:
    parent = _publish(tmp_path, _frame("2025-12-31"), "a")
    child = _publish(tmp_path, _frame("2026-01-02"), "b", parent)
    diff = revision_diff(parent, child)
    resolved = resolve_dataset_revision(
        object_root=tmp_path / "objects",
        manifest=child,
        as_of=pd.Timestamp("2025-12-31").date(),
    )

    assert diff["reused"]
    assert diff["added"]
    assert not diff["changed"]
    assert resolved["session_date"].max() == pd.Timestamp("2025-12-31")
    assert len(resolved) == 6


def test_historical_action_rewrite_changes_only_affected_bucket(tmp_path: Path) -> None:
    parent = _publish(tmp_path, _frame("2025-12-31"), "c")
    child = _publish(tmp_path, _frame("2025-12-31", revise_2025_a=True), "d", parent)
    diff = revision_diff(parent, child)

    assert len(diff["changed"]) == 1
    assert diff["reused"]


def test_stable_asset_buckets_enforce_maximum() -> None:
    assignments = stable_asset_buckets(
        tuple(f"asset-{index}" for index in range(101)),
        maximum_assets_per_bucket=32,
    )
    counts: dict[int, int] = {}
    for bucket in assignments.values():
        counts[bucket] = counts.get(bucket, 0) + 1

    assert max(counts.values()) <= 32
