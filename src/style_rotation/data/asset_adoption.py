"""Adopt verified existing files into asset-owned heads without copying data."""

from pathlib import Path
from uuid import UUID

import numpy as np
import pandas as pd
from sqlalchemy import text

from style_rotation.data.market_numeric import numeric_equal
from style_rotation.data.revision.reader import DatasetReadRequest
from style_rotation.data.unified import UnifiedAssetData


def adopt_market_revision(engine, data_root: Path, revision_id):
    service = UnifiedAssetData(engine, data_root, historical_assembly=True)
    service._candidate()
    with engine.connect() as c:
        revision = (
            c.execute(
                text("SELECT * FROM data.dataset_revision WHERE dataset_revision_id=:id"),
                dict(id=revision_id),
            )
            .mappings()
            .one()
        )
        if not c.scalar(
            text(
                "SELECT EXISTS(SELECT 1 FROM data.dataset_quality_assessment WH"
                "ERE dataset_revision_id=:id AND admission_status='passed' AND "
                "blocker_count=0)"
            ),
            dict(id=revision_id),
        ):
            raise ValueError("asset_revision_quality_not_passed")
        identities = {
            str(r.listing_sid): str(r.security_sid)
            for r in c.execute(text("SELECT listing_sid,security_sid FROM catalog.listing"))
        }
    frame = service.reader.read(
        dataset_revision_id=revision_id,
        revision_fingerprint=revision["revision_fingerprint"],
        data_root=data_root,
        request=DatasetReadRequest(),
    ).frame
    required = {"listing_sid", "security_sid", "session_date", "close_as_traded", "close_adj"}
    if frame.empty or not required <= set(frame):
        raise ValueError("asset_market_schema_missing")
    frame = frame.copy()
    frame["listing_sid"] = frame.listing_sid.astype(str)
    frame["security_sid"] = frame.security_sid.astype(str)
    frame["session_date"] = pd.to_datetime(frame.session_date)
    if frame.duplicated(["listing_sid", "session_date"]).any():
        raise ValueError("asset_market_duplicate_session")
    if frame.listing_sid.map(identities).ne(frame.security_sid).any():
        raise ValueError("asset_market_security_identity_conflict")
    from style_rotation.data.listing_identity import listing_aliases

    aliases = {str(k) for k in listing_aliases(engine)}
    if aliases & set(frame.listing_sid):
        raise ValueError("intake_contains_retired_listing_rebuild_under_canonical_identity")
    count = 0
    reused = 0
    with engine.begin() as c:
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            dict(key="unified-market-adoption"),
        )
        for listing, group in frame.groupby("listing_sid", sort=True):
            adopted_revision = revision_id
            # Same lock as single-asset publication; prevent concurrent lost updates.
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                dict(key=f"asset:market_daily_bar:{listing}"),
            )
            head = (
                c.execute(
                    text(
                        "SELECT * FROM data.asset_dimension_head WHERE listing_sid=:id "
                        "AND dimension_key='market_daily_bar' FOR UPDATE"
                    ),
                    dict(id=listing),
                )
                .mappings()
                .first()
            )
            if head and head["dataset_revision_id"] == revision_id:
                reused += 1
                continue
            parent = None
            if head:
                from style_rotation.data.market_history import extend_listing_history

                reference = service.reference(
                    UUID(listing), "market_daily_bar", revision_id=head["dataset_revision_id"]
                )
                from datetime import date

                from style_rotation.data.ready_market import read_ready
                from style_rotation.data.security_history import SecurityHistoryReference

                try:
                    old = read_ready(
                        service,
                        SecurityHistoryReference(
                            reference.security_sid,
                            date.max,
                            reference.knowledge_cutoff_at,
                            (reference,),
                            (),
                        ),
                    )
                except LookupError:
                    # Only maintenance can bootstrap a pre-W2 source history.
                    old = service.read(reference)
                old = old.copy()
                old["session_date"] = pd.to_datetime(old.session_date)
                from style_rotation.data.market_correction import (
                    publish_correction,
                    reconcile_volume_revision,
                )

                old_days, new_days = set(old.session_date), set(group.session_date)
                if existing_source_dominates(old, group):
                    reused += 1
                    continue
                if old_days == new_days and market_coordinates_equal(old, group):
                    reused += 1
                    continue
                if old_days <= new_days:
                    # Complete canonical corrections remain immutable replacements.
                    parent = None
                else:
                    full_correction = False
                    correction_inputs = ()
                    try:
                        corrected = reconcile_volume_revision(old, group)
                    except ValueError as error:
                        if str(error) != "asset_revision_requires_complete_correction":
                            raise ValueError(f"{error}:{listing}") from error
                        from style_rotation.data.complete_history import rebuild_complete_history
                        from style_rotation.data.ingestion.lake import DockerVolumeBlobStore

                        with engine.connect() as identity_connection:
                            listing_record = dict(
                                identity_connection.execute(
                                    text("SELECT * FROM catalog.listing WHERE listing_sid=:id"),
                                    dict(id=listing),
                                )
                                .mappings()
                                .one()
                            )
                        corrected, correction_input = rebuild_complete_history(
                            engine,
                            DockerVolumeBlobStore(),
                            listing_record,
                            old,
                            max(old.session_date.max(), group.session_date.max()).date(),
                            minimum_fetched_at=max(
                                revision["knowledge_cutoff_at"], reference.knowledge_cutoff_at
                            ),
                        )
                        full_correction = True
                        correction_inputs = (correction_input,)
                    if corrected is not None:
                        adopted_revision = publish_correction(
                            service,
                            corrected,
                            reference,
                            revision,
                            [
                                "complete_source_history_reconstruction"
                                if full_correction
                                else "verified_provider_volume_revision"
                            ],
                            policy=(
                                "canonical_full_source_history.v1"
                                if full_correction
                                else "asset_volume_correction.v1"
                            ),
                            extra_inputs=correction_inputs,
                        )
                    elif group.session_date.max() <= old.session_date.max():
                        reused += 1
                        continue
                    else:
                        complete = extend_listing_history(old, group)
                        adopted_revision = publish_correction(
                            service,
                            complete,
                            reference,
                            revision,
                            ["verified_history_append"],
                            policy="canonical_asset_history.v1",
                        )
                    parent = None
                c.execute(
                    text(
                        "INSERT INTO data.asset_history_link "
                        "(listing_sid,dimension_key,dataset_revision_id) "
                        "VALUES(:listing,'market_daily_bar',:revision) ON CONFLICT DO NOTHING"
                    ),
                    dict(listing=listing, revision=head["dataset_revision_id"]),
                )
            existing_link = c.execute(
                text(
                    "SELECT parent_dataset_revision_id FROM data.asset_history_link "
                    "WHERE listing_sid=:listing AND dimension_key='market_daily_bar' "
                    "AND dataset_revision_id=:revision"
                ),
                dict(listing=listing, revision=adopted_revision),
            ).first()
            if existing_link is not None and existing_link[0] != parent:
                raise ValueError("asset_history_link_is_immutable")
            c.execute(
                text(
                    "INSERT INTO data.asset_history_link "
                    "(listing_sid,dimension_key,dataset_revision_id,parent_dataset_revision_id) "
                    "VALUES(:listing,'market_daily_bar',:revision,:parent) ON CONFLICT DO NOTHING"
                ),
                dict(listing=listing, revision=adopted_revision, parent=parent),
            )
            c.execute(
                text(
                    "INSERT INTO data.asset_dimension_head (listing_sid,dimension_k"
                    "ey,dataset_revision_id,generation) VALUES(:listing,'market_dai"
                    "ly_bar',:revision,:generation) ON CONFLICT(listing_sid,dimensi"
                    "on_key) DO UPDATE SET dataset_revision_id=excluded.dataset_rev"
                    "ision_id,generation=excluded.generation,updated_at=now()"
                ),
                dict(
                    listing=listing,
                    revision=adopted_revision,
                    generation=1 if head is None else head["generation"] + 1,
                ),
            )
            count += 1
    return dict(
        revision_id=str(revision_id),
        published_assets=count,
        reused_assets=reused,
        physical_files_copied=0,
    )


def market_facts_equal(left, right):
    """Compare economic payloads, including volume/actions, not download lineage."""
    names = (
        "open_as_traded",
        "high_as_traded",
        "low_as_traded",
        "close_as_traded",
        "open_adj",
        "high_adj",
        "low_adj",
        "close_adj",
        "volume",
        "volume_as_traded",
        "volume_provider_split_normalized",
        "cash_dividend",
        "capital_gain_distribution",
        "split_ratio",
    )
    columns = [name for name in names if name in left.columns or name in right.columns]
    if not set(columns) <= set(left.columns) & set(right.columns):
        return False
    a = left.set_index("session_date").sort_index()
    b = right.set_index("session_date").sort_index()
    if not a.index.equals(b.index):
        return False
    return np.array_equal(
        a[columns].to_numpy(dtype=float), b[columns].to_numpy(dtype=float), equal_nan=True
    )


def market_coordinates_equal(left, right):
    """Field-specific numeric facts, one positive adjusted OHLC coordinate ratio."""
    if (
        left.empty
        or right.empty
        or left.session_date.duplicated().any()
        or right.session_date.duplicated().any()
    ):
        return False
    a = left.set_index("session_date").sort_index()
    b = right.set_index("session_date").sort_index()
    if not a.index.equals(b.index):
        return False
    from style_rotation.data.market_coordinates import align_share_coordinate

    try:
        b = align_share_coordinate(a, b)
    except ValueError:
        return False
    for f in (a, b):
        if "security_distribution_value" not in f:
            f["security_distribution_value"] = 0.0
        else:
            f["security_distribution_value"] = f.security_distribution_value.fillna(0.0)
    exact = {
        "security_distribution_value",
        "security_sid",
        "listing_sid",
        "currency",
        "known_at",
        "close_as_traded",
        "open_as_traded",
        "high_as_traded",
        "low_as_traded",
        "volume",
        "volume_as_traded",
        "volume_provider_split_normalized",
        "cash_dividend",
        "capital_gain_distribution",
        "split_ratio",
    }
    fields = exact & (set(a) | set(b))
    if (
        not {"close_as_traded", "cash_dividend", "capital_gain_distribution", "split_ratio"}
        <= fields
    ):
        return False
    if not fields <= set(a) & set(b):
        return False
    for c in fields:
        if c in {"security_sid", "listing_sid", "currency", "known_at"}:
            if not (a[c].eq(b[c]).fillna(False) | (a[c].isna() & b[c].isna())).all():
                return False
        elif not numeric_equal(c, a[c], b[c]):
            return False
    adjusted = [f"{key}_adj" for key in ("open", "high", "low", "close")]
    if not set(adjusted) <= set(a) & set(b):
        return False
    av, bv = a[adjusted].to_numpy(dtype=float), b[adjusted].to_numpy(dtype=float)
    if not (np.isfinite(av).all() and np.isfinite(bv).all() and (av > 0).all() and (bv > 0).all()):
        return False
    scale = av[-1, 3] / bv[-1, 3]
    return bool(np.allclose(av, bv * scale, rtol=1e-10, atol=1e-10))


def existing_source_dominates(old, incoming):
    """A replayed intake cannot roll back observations captured more recently.

    Compare row provenance, not publication time: a newly packaged old response
    is still old evidence. Equal timestamps do not hide a real fact conflict.
    """
    if "source_as_of_at" not in old or "source_as_of_at" not in incoming:
        return False
    matched = incoming[["session_date", "source_as_of_at"]].merge(
        old[["session_date", "source_as_of_at"]], on="session_date", suffixes=("_new", "_old")
    )
    return len(matched) == len(incoming) and bool(
        (
            pd.to_datetime(matched.source_as_of_at_old, utc=True)
            > pd.to_datetime(matched.source_as_of_at_new, utc=True)
        ).all()
    )
