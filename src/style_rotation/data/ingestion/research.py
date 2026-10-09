"""Publish new research releases from the same accepted facts as production.

Old research snapshots are immutable. Historical index membership cannot be
extrapolated from a current index snapshot.
"""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import numpy as np
import pandas as pd
from sqlalchemy import text

from style_rotation.config.current_release import current_contract_component_sha256
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.baseline import (
    DatasetAssessment,
    FixedMembershipRow,
    ResearchAssetBinding,
    ResearchAssetStateRow,
    RevisionInput,
    V024BaselineRepository,
)
from style_rotation.data.ingestion.gaps import assess_release_gaps
from style_rotation.data.production import PRODUCTION_LANES, ProductionLane
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.revision.contracts import publish_dataset_revision
from style_rotation.data.revision.quality import assess_dataset_revision
from style_rotation.data.revision.reader import DatasetRevisionReader


def fixed_market_inputs(history, recent, required_listings):
    """Shared files may contain other pools; declared members must never disappear."""
    required = {str(s) for s in required_listings}
    if not required:
        raise ValueError("research_fixed_market_scope_empty")
    for frame in (history, recent):
        if not required <= set(frame.listing_sid.astype(str)):
            raise ValueError("research_fixed_market_scope_missing")
    return tuple(
        frame.loc[frame.listing_sid.astype(str).isin(required)].copy()
        for frame in (history, recent)
    )


def extend_market_history(
    old: pd.DataFrame, fresh: pd.DataFrame, cutoff: Any, target: Any, expected_sessions: Any = None
) -> pd.DataFrame:
    """Bridge coordinate scale using overlap; refuse inconsistent price evidence."""
    old = old.copy()
    fresh = fresh.copy()
    for frame in (old, fresh):
        frame["listing_sid"] = frame.listing_sid.astype(str)
        frame["session_date"] = pd.to_datetime(frame.session_date)
        if frame.listing_sid.isin(["None", "nan", "<NA>"]).any() or frame.session_date.isna().any():
            raise ValueError("research_asset_or_session_identity_missing")
        if frame.duplicated(["listing_sid", "session_date"]).any():
            raise ValueError("research_duplicate_asset_session")
        frame.sort_values(["listing_sid", "session_date"], inplace=True)
    # This append path is only admitted for fixed research selections. Never let
    # a partial provider response shrink the denominator and advance the release.
    missing = set(old.listing_sid) - set(fresh.listing_sid)
    if missing:
        raise ValueError(f"research_asset_tail_missing:{len(missing)}")
    parts = [old]
    old_indices = old.groupby("listing_sid", sort=False).indices
    for listing, rows in fresh.groupby("listing_sid"):
        positions = old_indices.get(listing)
        history = old.iloc[positions] if positions is not None else old.iloc[:0]
        if history.empty:
            raise ValueError("research_new_listing_requires_history_admission")
        overlap = history.merge(
            rows, on=["listing_sid", "session_date"], suffixes=("_old", "_new")
        ).tail(10)
        if overlap.empty:
            raise ValueError("research_append_requires_overlap_evidence")
        if not np.allclose(
            overlap.close_as_traded_old, overlap.close_as_traded_new, rtol=1e-4, atol=1e-5
        ):
            raise ValueError("research_overlap_as_traded_prices_differ")
        ratios = (
            overlap.close_provider_split_normalized_old
            / overlap.close_provider_split_normalized_new
        )
        if not np.allclose(ratios, ratios.iloc[-1], rtol=1e-4, atol=1e-8):
            raise ValueError("research_overlap_coordinate_is_not_constant")
        scale = float(ratios.iloc[-1])
        tail = rows.loc[
            rows.session_date.gt(pd.Timestamp(cutoff)) & rows.session_date.le(pd.Timestamp(target))
        ].copy()
        if tail.empty or tail.session_date.max().date() != target:
            raise ValueError("research_asset_tail_not_current")
        if expected_sessions is not None and set(tail.session_date.dt.date) != set(
            expected_sessions
        ):
            raise ValueError("research_asset_tail_has_session_gaps")
        for key in ["open", "high", "low", "close"]:
            tail[f"{key}_provider_split_normalized"] *= scale
        tail["volume_provider_split_normalized"] /= scale
        for key in ["cash_dividend", "capital_gain_distribution"]:
            tail[key] *= scale
        parts.append(tail)
    merged = pd.concat(parts, ignore_index=True)
    if merged.duplicated(["listing_sid", "session_date"]).any():
        raise ValueError("research_duplicate_asset_session")
    return build_total_return_panel(
        merged.set_index(["listing_sid", "session_date"]).sort_index()
    ).reset_index()


def admit_shared_assets(engine, output_root, lane_key):
    """Publish accepted asset dimensions independently of member/compatibility work."""
    from style_rotation.data.asset_adoption import adopt_market_revision
    from style_rotation.data.asset_status import adopt_status_pool
    from style_rotation.data.status_recovery import recover_available_quarantines
    from style_rotation.data.unified import UnifiedAssetData

    lane = PRODUCTION_LANES[cast(ProductionLane, lane_key)]
    current = AssetPoolService(engine).resolve(
        profile="production_current", activation_channel=lane.activation_channel
    )
    shared = adopt_market_revision(
        engine, output_root / "asset-data", current.binding("valuation_market").dataset_revision_id
    )
    status = adopt_status_pool(engine, current)
    recovery = recover_available_quarantines(
        engine,
        UnifiedAssetData(engine, output_root / "asset-data", historical_assembly=True),
        current,
    )
    return dict(prices=shared, status=status, recovery=recovery)


def publish_research_tail(engine: Any, output_root: Path, lane_key: str) -> dict[str, Any]:
    """Derive compatibility output; asset admission is owned by admit_shared_assets."""
    result = _publish_compatibility_tail(engine, output_root, lane_key)
    from style_rotation.data.ingestion.fixed_membership import publish_fixed_membership_head

    result["dated_membership"] = publish_fixed_membership_head(engine, PRODUCTION_LANES[lane_key])
    return result


def bootstrap_shared_history(engine, output_root, lane_keys):
    """Explicit idempotent legacy import, never called by an experiment or tail publisher."""
    from style_rotation.data.asset_adoption import adopt_market_revision
    from style_rotation.data.asset_status import adopt_status_pool

    result = {}
    for key in lane_keys:
        lane = PRODUCTION_LANES[key]
        pool = AssetPoolService(engine).resolve(
            profile="research_backtest", activation_channel=lane.research_source_channel
        )
        result[key] = dict(
            prices=adopt_market_revision(
                engine,
                output_root / "asset-data",
                pool.binding("valuation_market").dataset_revision_id,
            ),
            status=adopt_status_pool(engine, pool),
        )
    return result


def _publish_compatibility_tail(engine: Any, output_root: Path, lane_key: str) -> dict[str, Any]:
    lane = PRODUCTION_LANES[cast(ProductionLane, lane_key)]
    pools = AssetPoolService(engine)
    old = pools.resolve(
        profile="research_backtest", activation_channel=lane.research_source_channel
    )
    new = pools.resolve(profile="production_current", activation_channel=lane.activation_channel)
    continuation = None
    if new.coverage_end > old.coverage_end and old.membership_mode != "fixed_research_selection":
        from style_rotation.data.ingestion.historical_continuation import (
            next_observed_production,
            prepare_continuation,
        )

        new = next_observed_production(engine, pools, lane, old, new)
        continuation = prepare_continuation(engine, old, new)
        from style_rotation.data.reviewed_lifecycle import current_events, terminal_states
        with engine.connect() as c:
            continuation["states"] = terminal_states(continuation["states"], current_events(c))
        from style_rotation.data.ingestion.historical_continuation import (
            maintain_asset_continuation,
        )

        maintain_asset_continuation(engine, output_root / "asset-data", old, new, continuation)
    with engine.connect() as connection:
        gap_assessment = assess_release_gaps(
            connection,
            old.universe_definition_id,
            old.coverage_start,
            max(old.coverage_end, new.coverage_end),
            continuation["states"] if continuation else old.asset_states,
        )
    if gap_assessment["blocked"]:
        raise ValueError(f"research_unresolved_member_price_gaps:{len(gap_assessment['blocked'])}")
    if new.coverage_end <= old.coverage_end:
        from style_rotation.data.ingestion.compatibility_references import (
            rebind_complete_references,
        )

        return rebind_complete_references(engine, old, new, data_root=output_root / "asset-data")
    reader = DatasetRevisionReader(
        engine, data_contract_sha256=current_contract_component_sha256("data_contracts")
    )
    repository = V024BaselineRepository(engine)
    root = output_root / "asset-data/research-continuous/shared"
    root.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    bindings = []
    cache: dict[Any, Any] = {}
    from style_rotation.data.canonical_references import canonical_reference_bindings

    references = canonical_reference_bindings(engine, output_root / "asset-data", old)
    for prior in old.bindings:
        if prior.dataset_role in references:
            ref = references[prior.dataset_role]
            bindings.append(
                ResearchAssetBinding(
                    ref.dataset_role,
                    ref.data_category,
                    ref.dataset_key,
                    ref.dataset_revision_id,
                    ref.quality_assessment_id,
                )
            )
            continue
        if (
            prior.dataset_role == "valuation_market"
            and engine.url.database == "style_rotation_v030_candidate"
        ):
            # The asset-owned head carries complete history. Both compatibility
            # aliases point to the same intake receipt, never a second history.
            from style_rotation.data.reference_publication import independent_reference_binding

            bindings.append(independent_reference_binding(repository, prior, new, complete=False))
            continue
        if prior.dataset_role == "implied_volatility":
            from style_rotation.data.reference_publication import independent_reference_binding

            bindings.append(independent_reference_binding(repository, prior, new))
            continue
        current = new.binding(prior.dataset_role)
        key = (prior.dataset_revision_id, current.dataset_revision_id, prior.dataset_role)
        if key in cache:
            revision, assessment = cache[key]
        else:

            def read(binding: Any) -> Any:
                return reader.read(
                    dataset_revision_id=binding.dataset_revision_id,
                    revision_fingerprint=binding.revision_fingerprint,
                    data_root=output_root / "asset-data",
                ).frame

            history = read(prior)
            recent = read(current)
            with engine.connect() as c:
                meta = (
                    c.execute(
                        text(
                            "SELECT d.dataset_key AS "
                            "domain,d.subject_identity,d.time_axis,d.availability_axis,r.schema_fingerprint"
                            " FROM data.dataset_revision r JOIN data.dataset_definition d "
                            "USING(dataset_key) WHERE dataset_revision_id=:id"
                        ),
                        {"id": current.dataset_revision_id},
                    )
                    .mappings()
                    .one()
                )
            extra_inputs = []
            if continuation and prior.dataset_role == "valuation_market":
                from style_rotation.data.ingestion.historical_continuation import (
                    extend_historical_market,
                )

                merged, extra_inputs = extend_historical_market(
                    engine, old, new, history, recent, continuation,
                    asset_data_root=output_root / "asset-data",
                )
                now = datetime.now(UTC)  # Includes actual automatic holding acquisition times.
            elif meta["domain"] == "market_daily_bar":
                from style_rotation.data.calendar import (
                    XNYSCalendarGenerator,
                    XSHGCalendarGenerator,
                )

                generator = (
                    XSHGCalendarGenerator() if lane.market_key == "CN" else XNYSCalendarGenerator()
                )
                expected = [
                    s.session_date
                    for s in generator.generate(
                        old.coverage_end + timedelta(days=1), new.coverage_end
                    ).sessions
                ]
                history = history.loc[
                    pd.to_datetime(history.session_date).dt.date.le(old.coverage_end)
                ]
                if prior.dataset_role == "valuation_market":
                    required = {s.listing_sid for s in old.asset_states}
                else:
                    from style_rotation.experiment.market_environment import (
                        resolve_market_execution_environment,
                    )

                    environment = resolve_market_execution_environment(old.runtime_scope())
                    if prior.dataset_role == environment.benchmark_dataset_role:
                        selected = AssetPoolService(engine).load_dataset(
                            old,
                            role=prior.dataset_role,
                            data_root=output_root / "asset-data",
                            enforce_asset_state=False,
                            reference_security_key=environment.benchmark_subject_security_key,
                        )
                        required = set(selected.listing_sid.astype(str))
                    else:
                        # Other reference roles (e.g. equal-weight benchmark) keep
                        # their entire declared historical series, never the pool scope.
                        required = set(history.listing_sid.astype(str))
                history, recent = fixed_market_inputs(history, recent, required)
                merged = extend_market_history(
                    history, recent, old.coverage_end, new.coverage_end, expected
                )
            else:
                axes = [meta["subject_identity"], meta["time_axis"]]
                merged = (
                    pd.concat([history, recent], ignore_index=True)
                    .drop_duplicates(axes, keep="last")
                    .sort_values(axes)
                )
            subject = meta["subject_identity"]
            time_axis = meta["time_axis"]
            source = tuple(
                dict.fromkeys(
                    (
                        prior.revision_fingerprint,
                        current.revision_fingerprint,
                        *(item.input_fingerprint for item in extra_inputs),
                    )
                )
            )
            generation = sha256_hexdigest(
                dict(parents=source, through=new.coverage_end, policy="continuous-research-v2")
            )
            manifest = publish_dataset_revision(
                object_root=root / "objects",
                manifest_root=root / "manifests",
                dataset_key=current.dataset_key,
                domain=meta["domain"],
                subject_identity=subject,
                time_axis=time_axis,
                availability_axis=meta["availability_axis"],
                frame=merged.set_index([subject, time_axis]),
                generation_fingerprint=generation,
                schema_fingerprint=meta["schema_fingerprint"],
                cleaning_version_fingerprint=sha256_hexdigest(
                    {"policy": "continuous-research-coordinate-v2"}
                ),
                source_identity_by_subject={str(x): source for x in merged[subject].unique()},
            )
            quality = assess_dataset_revision(manifest=manifest, frame=merged)
            if quality.blocker_count:
                raise ValueError(
                    "research_quality_blocked:" + str([f.reason_code for f in quality.findings])
                )
            revision = repository.publish_dataset_revision(
                manifest,
                knowledge_cutoff_at=now,
                inputs=tuple(
                    RevisionInput(
                        "dataset_revision", b.dataset_revision_id, b.revision_fingerprint, role, i
                    )
                    for i, (role, b) in enumerate(
                        [("prior_research", prior), ("accepted_production_facts", current)]
                    )
                )
                + tuple(
                    RevisionInput(x.input_kind, x.input_id, x.input_fingerprint, x.role, i + 2)
                    for i, x in enumerate(extra_inputs)
                ),
            )
            register_location(
                engine,
                output_root / "asset-data",
                revision,
                manifest.revision_fingerprint,
                root / "manifests" / (manifest.revision_fingerprint + ".json"),
            )
            assessment = DatasetAssessment(
                uuid.uuid5(uuid.NAMESPACE_URL, "research:" + manifest.revision_fingerprint),
                revision,
                "research_backtest",
                "continuous_research_v030",
                generation,
                "passed",
                0,
                {"quality": asdict(quality)},
                {
                    "append_only_research_release": True,
                    "first_seen_not_strict_historical_pit": True,
                },
                now,
            )
            repository.record_dataset_assessment(assessment)
            if current.dataset_key == "reference_rate_observation":
                from style_rotation.data.rate_publication import canonical_rate_quality

                canonical_rate_quality(engine, revision)
            cache[key] = (revision, assessment)
        bindings.append(
            ResearchAssetBinding(
                prior.dataset_role,
                prior.data_category,
                prior.dataset_key,
                revision,
                assessment.quality_assessment_id,
            )
        )
    if continuation:
        from style_rotation.data.ingestion.historical_continuation import (
            publish_continued_membership,
        )

        membership = publish_continued_membership(engine, old, new, now, continuation)
        states = continuation["states"]
    else:
        with engine.connect() as c:
            methodology = c.scalar(
                text(
                    "SELECT methodology_document FROM catalog.universe_definition WHERE "
                    "universe_definition_id=:id"
                ),
                {"id": old.universe_definition_id},
            )
            metadata = c.scalar(
                text(
                    "SELECT a.metadata_document FROM data.membership_revision m JOIN "
                    "lineage.artifact a USING(artifact_id) WHERE membership_revision_id=:id"
                ),
                {"id": old.membership_revision_id},
            )
            members = [
                dict(r)
                for r in c.execute(
                    text(
                        "SELECT security_sid,effective_from,effective_to,source_fingerprint "
                        "FROM data.universe_membership_interval WHERE "
                        "membership_revision_id=:id"
                    ),
                    {"id": old.membership_revision_id},
                ).mappings()
            ]
        membership = repository.publish_fixed_membership(
            universe_key=old.universe_key,
            methodology_document=methodology,
            members=tuple(FixedMembershipRow(**r) for r in members),
            knowledge_cutoff_at=now,
            coverage_end=new.coverage_end,
            qualified_import_snapshot_id=uuid.UUID(metadata["qualified_import_snapshot_id"]),
        )
        current_members = {s.security_sid for s in new.asset_states if s.population_available}
        states = tuple(
            ResearchAssetStateRow(
                s.security_sid,
                s.listing_sid,
                s.effective_from or old.coverage_start,
                new.coverage_end + timedelta(days=1)
                if s.security_sid in current_members
                and s.effective_to == old.coverage_end + timedelta(days=1)
                else s.effective_to or new.coverage_end + timedelta(days=1),
                s.reason_codes,
                s.is_member,
                s.has_usable_market_data,
                s.is_tradable,
                s.valuation_state,
            )
            for s in old.asset_states
        )
    from style_rotation.data.listing_identity import canonical_states

    publication = repository.publish_research_asset_pool(
        universe_definition_id=membership.universe_definition_id,
        membership_revision_id=membership.membership_revision_id,
        bindings=tuple(bindings),
        asset_states=canonical_states(engine, states),
        knowledge_cutoff_at=now,
        coverage_start=old.coverage_start,
        coverage_end=new.coverage_end,
        disclosure_document={
            **(continuation["disclosure"] if continuation else {}),
            "source_gap_assessment": gap_assessment,
            "continuous_research": True,
            "pool_display_name": old.display_name,
            "prior_release": str(old.asset_pool_revision_id),
            "production_fact_release": str(new.asset_pool_revision_id),
            "membership_policy": continuation.get(
                "policy", "consecutive_observed_members_unchanged"
            )
            if continuation
            else "same_fixed_research_selection",
            "historical_results_unchanged": False,
            "provider_pit_claim": False,
        },
        activation_channel=lane.research_source_channel,
    )
    head_generation = repository.compare_and_swap_asset_pool_head(
        usage_profile="research_backtest",
        activation_channel=lane.research_source_channel,
        asset_pool_revision_id=publication.asset_pool_revision_id,
        expected_generation=old.head_generation,
        activated_at=now,
    )
    return {
        "status": "research_published",
        "through": str(new.coverage_end),
        "generation": head_generation,
        "revision": str(publication.asset_pool_revision_id),
    }


def register_location(engine, data_root, revision, fingerprint, manifest_path):
    """Register a verified exact location at publication; existing locations are immutable."""
    import hashlib
    from pathlib import Path

    from sqlalchemy.dialects.postgresql import insert

    from style_rotation.data.revision.contracts import load_dataset_revision_manifest
    from style_rotation.persistence.v024_schema import V024_METADATA

    data_root = Path(data_root).resolve()
    manifest_path = Path(manifest_path).resolve()
    object_root = (manifest_path.parent.parent / "objects").resolve()
    if not manifest_path.is_relative_to(data_root) or not object_root.is_relative_to(data_root):
        raise ValueError("dataset_locator_escapes_root")
    if not object_root.is_dir():
        raise ValueError("dataset_locator_object_root_missing")
    manifest = load_dataset_revision_manifest(manifest_path)
    if manifest.revision_fingerprint != fingerprint:
        raise ValueError("dataset_locator_manifest_identity_differs")
    table = V024_METADATA.tables["data.dataset_object_locator"]
    document = dict(
        dataset_revision_id=revision,
        revision_fingerprint=fingerprint,
        storage_backend="local_filesystem",
        manifest_uri=manifest_path.relative_to(data_root).as_posix(),
        manifest_hash=hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
        object_root_uri=object_root.relative_to(data_root).as_posix(),
    )
    with engine.begin() as c:
        c.execute(
            insert(table)
            .values(
                **document,
                locator_fingerprint=sha256_hexdigest(document),
                registered_at=datetime.now(UTC),
            )
            .on_conflict_do_nothing(index_elements=[table.c.dataset_revision_id])
        )
        existing = (
            c.execute(table.select().where(table.c.dataset_revision_id == revision))
            .mappings()
            .one()
        )
        if any(str(existing[k]) != str(v) for k, v in document.items()):
            raise ValueError("dataset_locator_existing_identity_or_location_differs")
