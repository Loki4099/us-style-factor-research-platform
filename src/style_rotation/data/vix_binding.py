"""Publish verified VIX bytes and append a governed reference binding to SP500 pools."""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import Engine, insert, select

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolProfile, AssetPoolService
from style_rotation.data.baseline import (
    DatasetAssessment,
    ProductionAssetPoolPublication,
    ProductionEligibilityRow,
    ResearchAssetBinding,
    ResearchAssetPoolPublication,
    ResearchAssetStateRow,
    RevisionInput,
    V024BaselineRepository,
)
from style_rotation.data.refresh.planning import ProviderFetchRequest, ProviderRawResponse
from style_rotation.data.refresh.raw_snapshot import DailyRawSnapshotService
from style_rotation.data.revision.contracts import (
    load_dataset_revision_manifest,
    resolve_dataset_revision,
)
from style_rotation.data.revision.quality import assess_dataset_revision
from style_rotation.persistence.v024_schema import V024_METADATA


def register_vix_package(
    engine: Engine,
    *,
    package: Path,
    data_root: Path,
    profiles: tuple[AssetPoolProfile, ...] = ("research_backtest", "production_current"),
    snapshot_factory: Any = None,
) -> dict[str, object]:
    receipt = json.loads((package / "summary.json").read_bytes())
    source = receipt["source"]
    payload = (package / "raw" / (source["sha256"] + ".csv")).read_bytes()
    if (
        hashlib.sha256(payload).hexdigest() != source["sha256"]
        or len(payload) != source["byte_count"]
    ):
        raise ValueError("vix_raw_integrity_failed")
    manifest = load_dataset_revision_manifest(
        package / "manifests" / (receipt["revision_fingerprint"] + ".json")
    )
    if {subject for part in manifest.partitions for subject in part.subject_keys} != {"vix_daily"}:
        raise ValueError("vix_dataset_subject_differs_from_factor_contract")
    frame = resolve_dataset_revision(object_root=package / "objects", manifest=manifest)
    quality = assess_dataset_revision(manifest=manifest, frame=frame)
    if quality.blocker_count:
        raise ValueError("vix_quality_blocked")
    target = data_root / "vix-reference"
    fetched = datetime.fromisoformat(source["fetched_at"])
    identity = sha256_hexdigest({"source": source, "revision": manifest.revision_fingerprint})
    artifact = V024_METADATA.tables["lineage.artifact"]
    scope_id = uuid5(NAMESPACE_URL, "v026-vix-ingestion:" + identity)
    with engine.begin() as connection:
        if (
            connection.scalar(
                select(artifact.c.artifact_id).where(artifact.c.artifact_id == scope_id)
            )
            is None
        ):
            connection.execute(
                insert(artifact).values(
                    artifact_id=scope_id,
                    artifact_type="reference_ingestion_plan",
                    artifact_key="cboe_vix_daily:vix",
                    semantic_fingerprint=identity,
                    content_hash=identity,
                    storage_uri=None,
                    metadata_document={"source": source, "revision": manifest.revision_fingerprint},
                    published_at=fetched,
                )
            )
    raw = (snapshot_factory or DailyRawSnapshotService)(engine, object_root=target / "raw").publish(
        run_id=scope_id,
        scope_artifact_id=scope_id,
        provider_key="cboe_vix_daily",
        subject_identity="series_key",
        request=ProviderFetchRequest(
            subject_key="vix",
            provider_symbol="VIX",
            start=manifest.coverage_start,
            end_exclusive=manifest.coverage_end + timedelta(days=1),
            request_fingerprint=identity,
        ),
        response=ProviderRawResponse(
            payload=payload,
            requested_at=fetched,
            fetched_at=fetched,
            as_of_at=fetched,
            response_metadata={
                "series_key": "cboe_vix_daily",
                "media_type": "text/csv",
                "url": source["url"],
            },
            parser_version="cboe_vix_daily_v1",
        ),
    )
    # Raw observation above is durable even when the computation facts are unchanged.
    if engine.url.database == "style_rotation_v030_candidate":
        reused = _reuse_vix_facts(engine, data_root, profiles, manifest, frame)
        if reused is not None:
            return {**reused, "source_sha256": raw.payload_hash, "observation_only": True}
    for name in ("manifests", "objects"):
        shutil.copytree(package / name, target / name, dirs_exist_ok=True)
    repository = V024BaselineRepository(engine)
    revision = repository.publish_dataset_revision(
        manifest,
        knowledge_cutoff_at=fetched,
        inputs=(
            RevisionInput("source_snapshot", raw.snapshot_id, raw.payload_hash, "vix_source", 0),
        ),
    )
    # Register the served copy explicitly. Immutable ingestion packages may
    # coexist below the data root; discovery must not choose among duplicates.
    manifest_path = target / "manifests" / (manifest.revision_fingerprint + ".json")
    locator = {
        "dataset_revision_id": revision,
        "revision_fingerprint": manifest.revision_fingerprint,
        "storage_backend": "local_filesystem",
        "manifest_uri": manifest_path.resolve().relative_to(data_root.resolve()).as_posix(),
        "manifest_hash": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        "object_root_uri": (target / "objects")
        .resolve()
        .relative_to(data_root.resolve())
        .as_posix(),
    }
    locator_table = V024_METADATA.tables["data.dataset_object_locator"]
    with engine.begin() as connection:
        existing = (
            connection.execute(
                select(locator_table).where(locator_table.c.dataset_revision_id == revision)
            )
            .mappings()
            .one_or_none()
        )
        if existing is None:
            connection.execute(
                insert(locator_table).values(
                    **locator,
                    locator_fingerprint=sha256_hexdigest(locator),
                    registered_at=datetime.now(UTC),
                )
            )
        elif any(existing[key] != value for key, value in locator.items()):
            raise ValueError("vix_dataset_locator_differs")
    pools = AssetPoolService(engine)
    updated = []
    for head in pools.list_active():
        if head.profile not in profiles:
            continue
        if (
            head.universe_key != "sp500_historical_free_research"
            and head.activation_channel != "production_us_stock_sp500_current"
        ):
            continue
        pool = pools.resolve(profile=head.profile, activation_channel=head.activation_channel)
        if any(
            b.dataset_role == "implied_volatility" and b.dataset_revision_id == revision
            for b in pool.bindings
        ):
            updated.append(
                {
                    "channel": head.activation_channel,
                    "revision": str(pool.asset_pool_revision_id),
                    "reused": True,
                    "head_generation": head.generation,
                }
            )
            continue
        assessment = DatasetAssessment(
            quality_assessment_id=uuid5(
                NAMESPACE_URL, f"v026-vix-quality:{quality.fingerprint}:{head.profile}"
            ),
            dataset_revision_id=revision,
            usage_profile=head.profile,
            policy_key="v026_vix_reference_v1",
            policy_fingerprint=sha256_hexdigest(
                {"policy": "v026_vix_reference_v1", "profile": head.profile}
            ),
            admission_status="passed",
            blocker_count=0,
            finding_document=asdict(quality),
            disclosure_document={
                "source": source,
                "limitations": receipt["limitations"],
                "availability": receipt["cleaning"]["availability"],
            },
            assessed_at=datetime.now(UTC),
        )
        repository.record_dataset_assessment(assessment)
        bindings = tuple(
            ResearchAssetBinding(
                b.dataset_role,
                b.data_category,
                b.dataset_key,
                b.dataset_revision_id,
                b.quality_assessment_id,
            )
            for b in pool.bindings
            if b.dataset_role != "implied_volatility"
        ) + (
            ResearchAssetBinding(
                "implied_volatility",
                "daily_reference_market_observation",
                "reference_market_daily",
                revision,
                assessment.quality_assessment_id,
            ),
        )
        common: dict[str, Any] = dict(
            universe_definition_id=pool.universe_definition_id,
            membership_revision_id=pool.membership_revision_id,
            bindings=bindings,
            knowledge_cutoff_at=max(pool.knowledge_cutoff_at, fetched),
            coverage_start=pool.coverage_start,
            coverage_end=pool.coverage_end,
            disclosure_document={
                "predecessor_pool": str(pool.asset_pool_revision_id),
                "vix_source": source,
                "preserved_existing_membership_and_eligibility": True,
            },
            activation_channel=head.activation_channel,
        )
        publication: ResearchAssetPoolPublication | ProductionAssetPoolPublication
        if head.profile == "research_backtest":
            table = V024_METADATA.tables["data.research_asset_state_interval"]
            with engine.connect() as connection:
                records = (
                    connection.execute(
                        select(table).where(
                            table.c.asset_pool_revision_id == pool.asset_pool_revision_id
                        )
                    )
                    .mappings()
                    .all()
                )
            states = tuple(
                ResearchAssetStateRow(
                    **{k: r[k] for k in ResearchAssetStateRow.__dataclass_fields__}
                )
                for r in records
            )
            publication = repository.publish_research_asset_pool(**common, asset_states=states)
        else:
            table = V024_METADATA.tables["data.production_eligibility_snapshot"]
            with engine.connect() as connection:
                records = (
                    connection.execute(
                        select(table).where(
                            table.c.asset_pool_revision_id == pool.asset_pool_revision_id
                        )
                    )
                    .mappings()
                    .all()
                )
            eligibility = tuple(
                ProductionEligibilityRow(
                    **{k: r[k] for k in ProductionEligibilityRow.__dataclass_fields__}
                )
                for r in records
            )
            publication = repository.publish_production_asset_pool(
                **common,
                eligibility=eligibility,
                observed_at=max(records[0]["observed_at"], fetched),
            )
        generation = repository.compare_and_swap_asset_pool_head(
            usage_profile=head.profile,
            activation_channel=head.activation_channel,
            asset_pool_revision_id=publication.asset_pool_revision_id,
            expected_generation=head.generation,
            activated_at=datetime.now(UTC),
        )
        updated.append(
            {
                "channel": head.activation_channel,
                "revision": str(publication.asset_pool_revision_id),
                "reused": publication.reused,
                "head_generation": generation,
            }
        )
    return {
        "dataset_revision_id": str(revision),
        "source_sha256": raw.payload_hash,
        "pools": updated,
    }


def reference_facts_equal(left, right):
    """Observation timestamps do not change economic values or known_at."""

    def normalize(frame):
        frame = frame.reset_index() if "series_key" not in frame.columns else frame.copy()
        return (
            frame.drop(columns=["source_as_of_at"], errors="ignore")
            .sort_values(["series_key", "session_date"])
            .reset_index(drop=True)
            .sort_index(axis=1)
        )

    return normalize(left).equals(normalize(right))


def _reuse_vix_facts(engine, data_root, profiles, manifest, frame):
    pools = AssetPoolService(engine)
    reader = pools._dataset_reader
    accepted = []
    locator = V024_METADATA.tables["data.dataset_object_locator"]
    for head in pools.list_active():
        if head.profile not in profiles or (
            head.universe_key != "sp500_historical_free_research"
            and head.activation_channel != "production_us_stock_sp500_current"
        ):
            continue
        pool = pools.resolve(profile=head.profile, activation_channel=head.activation_channel)
        try:
            binding = pool.binding("implied_volatility")
        except LookupError:
            return None
        with engine.connect() as connection:
            uri = connection.scalar(
                select(locator.c.manifest_uri).where(
                    locator.c.dataset_revision_id == binding.dataset_revision_id
                )
            )
        if uri is None:
            return None
        path = (data_root / uri).resolve()
        if not path.is_relative_to(data_root.resolve()):
            raise ValueError("vix_manifest_outside_data_root")
        previous = load_dataset_revision_manifest(path)
        if any(
            getattr(previous, key) != getattr(manifest, key)
            for key in (
                "dataset_key",
                "domain",
                "subject_identity",
                "time_axis",
                "availability_axis",
                "schema_fingerprint",
                "cleaning_version_fingerprint",
                "coverage_start",
                "coverage_end",
            )
        ):
            return None
        old = reader.read(
            dataset_revision_id=binding.dataset_revision_id,
            revision_fingerprint=binding.revision_fingerprint,
            data_root=data_root,
        ).frame
        if not reference_facts_equal(old, frame):
            return None
        accepted.append((head, pool, binding))
    if not accepted or len({b.dataset_revision_id for _, _, b in accepted}) != 1:
        return None
    return {
        "dataset_revision_id": str(accepted[0][2].dataset_revision_id),
        "pools": [
            {
                "channel": h.activation_channel,
                "revision": str(p.asset_pool_revision_id),
                "reused": True,
                "head_generation": h.generation,
            }
            for h, p, _ in accepted
        ],
    }
