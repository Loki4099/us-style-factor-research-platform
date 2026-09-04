from __future__ import annotations

import hashlib
import uuid
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from style_rotation.data.revision.contracts import (
    AvailabilityAxis,
    DatasetRevisionManifest,
    RevisionDomain,
    SubjectIdentity,
    TimeAxis,
    publish_dataset_revision,
    publish_market_daily_revision,
    resolve_dataset_revision,
)


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _publish(
    root: Path,
    *,
    dataset_key: str,
    domain: RevisionDomain,
    subject_identity: SubjectIdentity,
    time_axis: TimeAxis,
    availability_axis: AvailabilityAxis,
    frame: pd.DataFrame,
    subjects: tuple[str, ...],
) -> DatasetRevisionManifest:
    return publish_dataset_revision(
        object_root=root / "objects",
        manifest_root=root / "manifests",
        dataset_key=dataset_key,
        domain=domain,
        subject_identity=subject_identity,
        time_axis=time_axis,
        availability_axis=availability_axis,
        frame=frame,
        generation_fingerprint="a" * 64,
        schema_fingerprint="b" * 64,
        cleaning_version_fingerprint="c" * 64,
        source_identity_by_subject={
            subject: (_fingerprint(subject),) for subject in subjects
        },
        maximum_subjects_per_bucket=2,
    )


def test_market_daily_envelope_uses_listing_identity_and_scoped_sources(
    tmp_path: Path,
) -> None:
    listing_sid = str(uuid.uuid5(uuid.NAMESPACE_URL, "listing:spy"))
    security_sid = str(uuid.uuid5(uuid.NAMESPACE_URL, "security:spy"))
    frame = pd.DataFrame(
        {
            "listing_sid": [listing_sid, listing_sid],
            "session_date": pd.to_datetime(["2026-01-02", "2026-01-05"]),
            "security_sid": [security_sid, security_sid],
            "close_adj": [1.0, 1.01],
        }
    ).set_index(["listing_sid", "session_date"])
    manifest = publish_market_daily_revision(
        object_root=tmp_path / "objects",
        manifest_root=tmp_path / "manifests",
        dataset_key="market",
        frame=frame,
        generation_fingerprint="a" * 64,
        schema_fingerprint="b" * 64,
        cleaning_version_fingerprint="c" * 64,
        source_identity_by_subject={listing_sid: ("d" * 64,)},
    )

    assert manifest.domain == "market_daily_bar"
    assert manifest.subject_identity == "listing_sid"
    assert manifest.time_axis == "session_date"
    assert manifest.availability_axis is None
    assert manifest.partitions[0].subject_keys == (listing_sid,)
    assert manifest.partitions[0].source_fingerprints_by_subject == {
        listing_sid: ("d" * 64,)
    }
    assert set(manifest.model_dump()).isdisjoint(
        {"dataset_kind", "instrument_domain", "listing_sids", "listing_bucket"}
    )


def test_reference_market_daily_envelope_and_asof_follow_session_axis(
    tmp_path: Path,
) -> None:
    frame = pd.DataFrame(
        {
            "series_key": ["SP500", "SP500"],
            "session_date": pd.to_datetime(["2025-12-31", "2026-01-02"]),
            "close": [6800.0, 6810.0],
        }
    ).set_index(["series_key", "session_date"])
    manifest = _publish(
        tmp_path,
        dataset_key="reference_market",
        domain="reference_market_daily",
        subject_identity="series_key",
        time_axis="session_date",
        availability_axis=None,
        frame=frame,
        subjects=("SP500",),
    )
    resolved = resolve_dataset_revision(
        object_root=tmp_path / "objects",
        manifest=manifest,
        as_of=date(2025, 12, 31),
    )

    assert len(manifest.partitions) == 2
    assert all("/subject_bucket=" in item.partition_key for item in manifest.partitions)
    assert resolved["session_date"].tolist() == [pd.Timestamp("2025-12-31")]


def test_reference_rate_requires_availability_and_asof_cuts_availability_axis(
    tmp_path: Path,
) -> None:
    frame = pd.DataFrame(
        {
            "series_key": ["DGS3MO", "DGS3MO"],
            "observation_date": pd.to_datetime(["2026-01-02", "2026-02-02"]),
            "available_date": pd.to_datetime(["2026-01-09", "2026-02-09"]),
            "annual_rate_percent": [3.5, 3.4],
        }
    ).set_index(["series_key", "observation_date"])
    manifest = _publish(
        tmp_path,
        dataset_key="rates",
        domain="reference_rate_observation",
        subject_identity="series_key",
        time_axis="observation_date",
        availability_axis="available_date",
        frame=frame,
        subjects=("DGS3MO",),
    )
    resolved = resolve_dataset_revision(
        object_root=tmp_path / "objects",
        manifest=manifest,
        as_of=date(2026, 1, 5),
    )

    assert manifest.availability_axis == "available_date"
    assert resolved.empty

    published = resolve_dataset_revision(
        object_root=tmp_path / "objects",
        manifest=manifest,
        as_of=date(2026, 1, 9),
    )
    assert published["observation_date"].tolist() == [pd.Timestamp("2026-01-02")]
    assert published["available_date"].tolist() == [pd.Timestamp("2026-01-09")]

    without_availability = frame.drop(columns="available_date")
    with pytest.raises(ValueError, match="requires available_date"):
        _publish(
            tmp_path / "invalid",
            dataset_key="rates",
            domain="reference_rate_observation",
            subject_identity="series_key",
            time_axis="observation_date",
            availability_axis="available_date",
            frame=without_availability,
            subjects=("DGS3MO",),
        )


def test_calendar_session_envelope_and_source_scope_are_strict(tmp_path: Path) -> None:
    frame = pd.DataFrame(
        {
            "calendar_key": ["XNYS", "XNYS"],
            "session_date": pd.to_datetime(["2026-01-02", "2026-01-05"]),
            "is_session": [True, True],
        }
    ).set_index(["calendar_key", "session_date"])
    manifest = _publish(
        tmp_path,
        dataset_key="calendars",
        domain="calendar_session",
        subject_identity="calendar_key",
        time_axis="session_date",
        availability_axis=None,
        frame=frame,
        subjects=("XNYS",),
    )

    assert manifest.domain == "calendar_session"
    assert manifest.subject_identity == "calendar_key"

    with pytest.raises(ValueError, match="subject scope does not match"):
        publish_dataset_revision(
            object_root=tmp_path / "invalid" / "objects",
            manifest_root=tmp_path / "invalid" / "manifests",
            dataset_key="calendars",
            domain="calendar_session",
            subject_identity="calendar_key",
            time_axis="session_date",
            frame=frame,
            generation_fingerprint="a" * 64,
            schema_fingerprint="b" * 64,
            cleaning_version_fingerprint="c" * 64,
            source_identity_by_subject={"OTHER": ("d" * 64,)},
        )
