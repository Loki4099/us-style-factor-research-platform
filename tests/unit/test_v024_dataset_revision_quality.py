from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import pandas as pd
import pytest
from sqlalchemy import Engine

from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.revision.contracts import publish_dataset_revision
from style_rotation.data.revision.publication import (
    DatasetRevisionPublication,
    DatasetRevisionPublicationService,
)
from style_rotation.data.revision.quality import assess_dataset_revision

SECURITY_SID = str(uuid.uuid5(uuid.NAMESPACE_URL, "quality-security:spy"))
LISTING_SID = str(uuid.uuid5(uuid.NAMESPACE_URL, "quality-listing:spy"))


def _manifest(tmp_path: Path, frame: pd.DataFrame):
    panel = frame.set_index(["listing_sid", "session_date"])
    return publish_dataset_revision(
        object_root=tmp_path / "objects",
        manifest_root=tmp_path / "manifests",
        dataset_key="test",
        domain="market_daily_bar",
        subject_identity="listing_sid",
        time_axis="session_date",
        frame=panel,
        generation_fingerprint="a" * 64,
        schema_fingerprint="b" * 64,
        cleaning_version_fingerprint="c" * 64,
        source_identity_by_subject={LISTING_SID: ("d" * 64,)},
    )


def _market_frame(sessions: list[str], closes: list[float]) -> pd.DataFrame:
    count = len(sessions)
    panel = pd.DataFrame(
        {
            "listing_sid": [LISTING_SID] * count,
            "security_sid": [SECURITY_SID] * count,
            "session_date": pd.to_datetime(sessions),
            "currency": ["USD"] * count,
            "open_provider_split_normalized": closes,
            "high_provider_split_normalized": [value + 1.0 for value in closes],
            "low_provider_split_normalized": [value - 1.0 for value in closes],
            "close_provider_split_normalized": closes,
            "volume_provider_split_normalized": [1_000.0] * count,
            "close_as_traded": closes,
            "cash_dividend": [0.0] * count,
            "capital_gain_distribution": [0.0] * count,
            "split_ratio": [0.0] * count,
            "source_as_of_at": [datetime(2026, 1, 6, tzinfo=UTC)] * count,
            "source_row_fingerprint": ["a" * 64] * count,
        }
    ).set_index(["listing_sid", "session_date"])
    return build_total_return_panel(panel).reset_index()


def test_revision_quality_blocks_bad_ohlc_and_reuses_unchanged_proof(tmp_path: Path) -> None:
    frame = _market_frame(["2026-01-02", "2026-01-05"], [100.0, 101.5])
    frame.loc[0, "high_provider_split_normalized"] = 99.0
    manifest = _manifest(tmp_path, frame)
    report = assess_dataset_revision(
        manifest=manifest,
        frame=frame,
        expected_time_values=(date(2026, 1, 2), date(2026, 1, 5)),
        prior_partition_proofs={
            item.partition_key: item.payload_hash for item in manifest.partitions
        },
    )

    assert report.status == "blocked"
    assert report.blocker_count == 2
    assert {item.reason_code for item in report.findings} == {
        "provider_ohlc_relation_invalid",
        "system_total_return_formula_mismatch",
    }
    assert report.checked_partition_count == 0
    assert report.reused_partition_proof_count == 1


def test_revision_quality_blocks_missing_session_without_synthetic_fill(
    tmp_path: Path,
) -> None:
    frame = _market_frame(["2026-01-02"], [100.0])
    report = assess_dataset_revision(
        manifest=_manifest(tmp_path, frame),
        frame=frame,
        expected_time_values=(date(2026, 1, 2), date(2026, 1, 5)),
    )

    assert report.status == "blocked"
    assert report.blocker_count == 1
    assert report.findings[0].reason_code == "missing_expected_time"
    assert report.findings[0].severity == "blocker"
    assert report.findings[0].subject_key == LISTING_SID


def test_revision_quality_recomputes_system_total_return_formula(tmp_path: Path) -> None:
    frame = _market_frame(["2026-01-02", "2026-01-05"], [100.0, 101.0])
    frame.loc[1, "close_adj"] = 1.5

    report = assess_dataset_revision(
        manifest=_manifest(tmp_path, frame),
        frame=frame,
    )

    assert report.status == "blocked"
    assert {item.reason_code for item in report.findings} == {
        "adjusted_ohlc_relation_invalid",
        "system_total_return_formula_mismatch",
    }


class _Rows:
    def __init__(self, row: dict[str, object] | None) -> None:
        self._row = row

    def mappings(self) -> _Rows:
        return self

    def one_or_none(self) -> dict[str, object] | None:
        return self._row


class _ActivationConnection:
    def __init__(self) -> None:
        self._rows = [
            _Rows({"dataset_key": "market", "quality_status": "warning"}),
            _Rows(None),
        ]

    def execute(self, *_: object, **__: object) -> _Rows:
        return self._rows.pop(0)


class _ActivationEngine:
    def __init__(self) -> None:
        self.connection = _ActivationConnection()

    def connect(self) -> Any:
        return nullcontext(self.connection)


def test_consumer_activation_rejects_a_nonpassing_revision() -> None:
    publication = DatasetRevisionPublication(
        dataset_revision_manifest_id=uuid.uuid4(),
        artifact_id=uuid.uuid4(),
        revision_fingerprint="a" * 64,
        reused=False,
    )

    with pytest.raises(ValueError, match="requires passed revision Quality"):
        DatasetRevisionPublicationService(cast(Engine, _ActivationEngine())).activate(
            publication=publication,
            dataset_key="market",
            channel_key="research_consumable",
            expected_prior_manifest_id=None,
            reason="test",
            dataset_publication_id=uuid.uuid4(),
            gate_assessment_id=uuid.uuid4(),
        )
