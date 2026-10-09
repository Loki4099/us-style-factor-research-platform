"""Maintenance-only reviewed reconciliation and immutable full-history corrections."""

from dataclasses import asdict
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import pandas as pd

from style_rotation.core.canonical import canonicalize, sha256_hexdigest
from style_rotation.data.market_numeric import VOLUME_FIELDS, numeric_equal

POLICY = "asset_volume_correction.v1"


def reconcile_volume_revision(old, fresh):
    """Return a complete corrected frame, or None when overlap has no revision.

    Price/action changes still require a separately reviewed correction. Normal
    vendor volume revisions are accepted only after all other facts reconcile.
    """
    from style_rotation.data.asset_adoption import market_coordinates_equal
    from style_rotation.data.market_history import extend_listing_history

    a, b = old.copy(), fresh.copy()
    for f in (a, b):
        f["session_date"] = pd.to_datetime(f.session_date)
    days = set(a.session_date) & set(b.session_date)
    if len(days) < 3:
        raise ValueError("asset_revision_insufficient_overlap")
    x = a.loc[a.session_date.isin(days)].sort_values("session_date")
    y = b.loc[b.session_date.isin(days)].sort_values("session_date")
    fields = VOLUME_FIELDS & (set(x) | set(y))
    if not market_coordinates_equal(x.drop(columns=list(fields)), y.drop(columns=list(fields))):
        raise ValueError("asset_revision_requires_complete_correction")
    scale = float(
        x.close_provider_split_normalized.iloc[-1] / y.close_provider_split_normalized.iloc[-1]
    )
    changed = {}
    for field in fields:
        if field not in x or field not in y:
            raise ValueError("asset_revision_volume_schema_differs")
        values = y[field].to_numpy(dtype=float)
        if field == "volume_provider_split_normalized":
            values = values / scale
        if not np.isfinite(values).all() or (values < 0).any():
            raise ValueError("asset_revision_invalid_volume")
        if not numeric_equal(field, x[field], values):
            changed[field] = values
    if not changed:
        return None
    joined = extend_listing_history(a, b).set_index("session_date")
    for field, values in changed.items():
        joined.loc[x.session_date, field] = values
    # Only changed economic rows receive fresh provenance; history is not rewritten.
    joined.loc[x.session_date, "source_row_fingerprint"] = y.source_row_fingerprint.to_numpy()
    joined.loc[x.session_date, "source_as_of_at"] = y.source_as_of_at.to_numpy()
    return joined.reset_index()


def publish_correction(
    service, frame, old_reference, source, disclosures, *, policy=POLICY, extra_inputs=()
):
    from style_rotation.data.baseline import (
        DatasetAssessment,
        RevisionInput,
        V024BaselineRepository,
    )
    from style_rotation.data.ingestion.research import register_location
    from style_rotation.data.revision.contracts import publish_dataset_revision
    from style_rotation.data.revision.quality import assess_dataset_revision

    sources = list(
        dict.fromkeys(
            [
                (old_reference.dataset_revision_id, old_reference.revision_fingerprint),
                (source["dataset_revision_id"], source["revision_fingerprint"]),
            ]
        )
    )
    key = sha256_hexdigest(
        dict(
            policy=policy,
            listing=str(old_reference.listing_sid),
            sources=sources,
            disclosures=disclosures,
            extra_inputs=[asdict(item) for item in extra_inputs],
            cleaning_findings=canonicalize(frame.attrs.get("cleaning_findings", ())),
        )
    )
    root = service.data_root / "asset-corrections"
    manifest = publish_dataset_revision(
        object_root=root / "objects",
        manifest_root=root / "manifests",
        dataset_key=source["dataset_key"],
        domain="market_daily_bar",
        subject_identity="listing_sid",
        time_axis="session_date",
        frame=frame.set_index(["listing_sid", "session_date"]).sort_index(),
        generation_fingerprint=key,
        schema_fingerprint=source["schema_fingerprint"],
        cleaning_version_fingerprint=sha256_hexdigest(dict(policy=policy)),
        source_identity_by_subject={str(old_reference.listing_sid): tuple(fp for _, fp in sources)},
    )
    quality = assess_dataset_revision(manifest=manifest, frame=frame)
    if quality.blocker_count:
        raise ValueError(
            "asset_correction_quality_blocked:"
            + ",".join(sorted({f.reason_code for f in quality.findings if f.severity == "blocker"}))
        )
    repo = V024BaselineRepository(service.engine)
    revision = repo.publish_dataset_revision(
        manifest,
        knowledge_cutoff_at=max(
            old_reference.knowledge_cutoff_at,
            source["knowledge_cutoff_at"],
            pd.to_datetime(frame["source_as_of_at"], utc=True).max().to_pydatetime(),
        ),
        inputs=tuple(
            RevisionInput("dataset_revision", rid, fp, "source_history", i)
            for i, (rid, fp) in enumerate(sources)
        )
        + tuple(extra_inputs),
    )
    register_location(
        service.engine,
        service.data_root,
        revision,
        manifest.revision_fingerprint,
        root / "manifests" / (manifest.revision_fingerprint + ".json"),
    )
    repo.record_dataset_assessment(
        DatasetAssessment(
            uuid5(NAMESPACE_URL, policy + manifest.revision_fingerprint),
            revision,
            "research_backtest",
            policy,
            key,
            "passed",
            0,
            {
                "quality": asdict(quality),
                "source_cleaning_findings": canonicalize(frame.attrs.get("cleaning_findings", ())),
            },
            {
                "corrections": disclosures,
                "prior_revision": str(old_reference.dataset_revision_id),
                "source_revision": str(source["dataset_revision_id"]),
                "old_evidence_preserved": True,
            },
            datetime.now(UTC),
        )
    )
    return revision
