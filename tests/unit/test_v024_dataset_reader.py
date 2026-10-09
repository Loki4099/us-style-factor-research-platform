from __future__ import annotations

import hashlib
import uuid
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from style_rotation.data.revision.contracts import publish_market_daily_revision
from style_rotation.data.revision.reader import (
    DatasetReadRequest,
    plan_dataset_revision_read,
    read_dataset_revision,
)


def _published(root: Path, *, maximum_subjects_per_bucket=1):
    listing_sids = tuple(
        sorted(str(uuid.uuid5(uuid.NAMESPACE_URL, f"wp41-listing:{index}")) for index in range(4))
    )
    rows: list[dict[str, object]] = []
    for listing_sid in listing_sids:
        security_sid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"security:{listing_sid}"))
        for session in pd.to_datetime(["2024-12-31", "2025-12-31", "2026-01-02"]):
            rows.append(
                {
                    "listing_sid": listing_sid,
                    "security_sid": security_sid,
                    "session_date": session,
                    "close_adj": 100.0,
                    "unused_payload": "not-projected",
                }
            )
    frame = pd.DataFrame(rows).set_index(["listing_sid", "session_date"])
    manifest = publish_market_daily_revision(
        object_root=root / "objects",
        manifest_root=root / "manifests",
        dataset_key="market_daily_bar",
        frame=frame,
        generation_fingerprint="a" * 64,
        schema_fingerprint="b" * 64,
        cleaning_version_fingerprint="c" * 64,
        source_identity_by_subject={
            listing_sid: (hashlib.sha256(listing_sid.encode()).hexdigest(),)
            for listing_sid in listing_sids
        },
        maximum_subjects_per_bucket=maximum_subjects_per_bucket,
    )
    return manifest, listing_sids


def test_reader_prunes_year_subject_bucket_and_columns(tmp_path: Path) -> None:
    manifest, listing_sids = _published(tmp_path)
    request = DatasetReadRequest(
        start=date(2026, 1, 1),
        end=date(2026, 1, 2),
        subject_keys=(listing_sids[0],),
        columns=("close_adj",),
    )
    plan = plan_dataset_revision_read(manifest, request)
    result = read_dataset_revision(
        object_root=tmp_path / "objects",
        manifest=manifest,
        request=request,
        plan=plan,
    )

    assert len(plan.partition_keys) == 1
    assert plan.total_partition_count == 12
    assert result.verified_object_count == 1
    assert result.frame["listing_sid"].tolist() == [listing_sids[0]]
    assert result.frame["session_date"].tolist() == [pd.Timestamp("2026-01-02")]
    assert set(result.frame) == {"listing_sid", "session_date", "close_adj"}


def test_reader_verifies_only_selected_objects_but_fails_on_selected_corruption(
    tmp_path: Path,
) -> None:
    manifest, listing_sids = _published(tmp_path)
    request = DatasetReadRequest(
        start=date(2026, 1, 1),
        end=date(2026, 1, 2),
        subject_keys=(listing_sids[0],),
    )
    plan = plan_dataset_revision_read(manifest, request)
    selected = next(
        item for item in manifest.partitions if item.partition_key in plan.partition_keys
    )
    unselected = next(item for item in manifest.partitions if item.year == 2024)
    (tmp_path / "objects" / unselected.relative_object_path).write_bytes(b"corrupt")

    read_dataset_revision(
        object_root=tmp_path / "objects",
        manifest=manifest,
        request=request,
        plan=plan,
    )
    (tmp_path / "objects" / selected.relative_object_path).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="object size differs"):
        read_dataset_revision(
            object_root=tmp_path / "objects",
            manifest=manifest,
            request=request,
            plan=plan,
        )


def test_reader_rejects_noncanonical_or_out_of_revision_requests(tmp_path: Path) -> None:
    manifest, listing_sids = _published(tmp_path)
    with pytest.raises(ValueError, match="sorted and unique"):
        DatasetReadRequest(subject_keys=(listing_sids[1], listing_sids[0]))
    with pytest.raises(ValueError, match="escapes"):
        plan_dataset_revision_read(
            manifest,
            DatasetReadRequest(start=date(2023, 12, 31)),
        )
    with pytest.raises(LookupError, match="unknown subjects"):
        plan_dataset_revision_read(
            manifest,
            DatasetReadRequest(subject_keys=(str(uuid.uuid4()),)),
        )


def test_bounded_payload_cache_reuses_reads_without_hiding_corruption(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from style_rotation.data.revision.reader import DatasetRevisionReader

    manifest, listing_sids = _published(tmp_path)
    reader = DatasetRevisionReader(
        Mock(), data_contract_sha256="a" * 64, maximum_payload_bytes=1024 * 1024
    )
    request = DatasetReadRequest(
        start=date(2026, 1, 1), end=date(2026, 1, 2), subject_keys=(listing_sids[0],)
    )
    read = Mock(wraps=pd.read_parquet)
    monkeypatch.setattr(pd, "read_parquet", read)
    kwargs = dict(
        object_root=tmp_path / "objects",
        manifest=manifest,
        request=request,
        verifier=reader._verify_object,
        payload_reader=reader._read_payload,
    )
    first = read_dataset_revision(**kwargs)
    first.frame.loc[:, "close_adj"] = 999
    second = read_dataset_revision(**kwargs)
    assert second.frame.close_adj.iloc[0] == 100
    assert read.call_count == 1
    assert reader._payload_bytes <= reader._maximum_payload_bytes
    part = next(p for p in manifest.partitions if p.partition_key in second.plan.partition_keys)
    (tmp_path / "objects" / part.relative_object_path).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="object size differs"):
        read_dataset_revision(**kwargs)


def test_evicted_shared_partition_pushes_down_only_after_full_validation(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from style_rotation.data.revision.reader import DatasetRevisionReader

    manifest, ids = _published(tmp_path, maximum_subjects_per_bucket=4)
    reader = DatasetRevisionReader(Mock(), data_contract_sha256="a" * 64, maximum_payload_bytes=1)
    parquet = Mock(wraps=pd.read_parquet)
    monkeypatch.setattr(pd, "read_parquet", parquet)

    def read(sid):
        request = DatasetReadRequest(
            start=date(2026, 1, 1), end=date(2026, 1, 2), subject_keys=(sid,)
        )
        return read_dataset_revision(
            object_root=tmp_path / "objects",
            manifest=manifest,
            request=request,
            verifier=reader._verify_object,
            payload_reader=lambda p, part, m, projection: reader._read_payload(
                p, part, m, projection, request.subject_keys
            ),
        )

    first = read(ids[0])
    assert "filters" not in parquet.call_args.kwargs
    second = read(ids[1])
    assert parquet.call_args.kwargs["filters"] == [("listing_sid", "in", [ids[1]])]
    assert first.frame.listing_sid.tolist() == [ids[0]]
    assert second.frame.listing_sid.tolist() == [ids[1]]
    assert second.frame.close_adj.tolist() == [100.0]
    assert reader._payload_bytes == 0
    part = next(p for p in manifest.partitions if p.partition_key in second.plan.partition_keys)
    path = tmp_path / "objects" / part.relative_object_path
    with pytest.raises(ValueError, match="row count differs"):
        reader._read_payload(
            path, part.model_copy(update={"row_count": 999}), manifest, None, (ids[1],)
        )
    path.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="object size differs"):
        read(ids[1])
