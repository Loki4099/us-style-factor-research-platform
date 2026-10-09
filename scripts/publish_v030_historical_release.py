"""Materialize a reviewed historical candidate release; activate only after validation."""

import argparse
import hashlib
import json
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text

from style_rotation.config.current_release import current_contract_component_sha256
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.baseline import (
    DatasetAssessment,
    ResearchAssetBinding,
    ResearchAssetStateRow,
    RevisionInput,
    V024BaselineRepository,
)
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.ingestion.historical_prices import (
    append_verified_listing,
    canonical_from_facts,
)
from style_rotation.data.ingestion.historical_states import audit_state_price_coverage
from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.ingestion.listing_bridge import repair_truncated_split_coordinate
from style_rotation.data.ingestion.providers import parse_yahoo_facts
from style_rotation.data.ingestion.quarantine import (
    ResearchQuarantine,
    publish_quarantined_research_pool,
)
from style_rotation.data.ingestion.research import extend_market_history, register_location
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.revision.contracts import publish_dataset_revision
from style_rotation.data.revision.quality import assess_dataset_revision
from style_rotation.data.revision.reader import DatasetReadRequest, DatasetRevisionReader


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--activate", action="store_true")
    parser.add_argument("--resume-policy")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    reports = root / "reports/v0.30/p1"
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_required")
    output = Path(cfg["output_root"])
    plan_path = reports / "historical-state-plan-20260930.json"
    plan = json.loads(plan_path.read_bytes())
    lane = PRODUCTION_LANES["us_stock_sp500"]
    pools = AssetPoolService(engine)
    old = pools.resolve(
        profile="research_backtest", activation_channel=lane.research_source_channel
    )
    new = pools.resolve(profile="production_current", activation_channel=lane.activation_channel)
    prior_report = reports / "historical-release-20260930.json"
    if args.resume_policy and prior_report.exists():
        previous = json.loads(prior_report.read_bytes())
        if (
            previous.get("activated")
            and previous.get("revision") == str(old.asset_pool_revision_id)
            and previous.get("materialization_policy") == args.resume_policy
        ):
            print(json.dumps(dict(status="already_active", **previous)), flush=True)
            engine.dispose()
            return
    if (
        str(old.asset_pool_revision_id) != plan["prior_release"]
        or str(new.asset_pool_revision_id) != plan["production_release"]
    ):
        raise ValueError("historical_plan_heads_changed")
    if plan["coverage"]["missing"] or plan["source_gap_assessment"]["blocked"]:
        raise ValueError("historical_plan_not_ready")
    target = date.fromisoformat(plan["target"])
    cutoff = datetime.fromisoformat(plan["checked_at"])
    member = json.loads((reports / "reviewed-membership-publication-20260930.json").read_bytes())
    if (
        member["membership_revision_id"] != plan["membership_revision"]
        or date.fromisoformat(member["through"]) < target
    ):
        raise ValueError("historical_membership_not_reviewed")
    states = tuple(
        ResearchAssetStateRow(
            **{
                **s,
                "security_sid": uuid.UUID(s["security_sid"]),
                "listing_sid": uuid.UUID(s["listing_sid"]),
                "effective_from": date.fromisoformat(s["effective_from"]),
                "effective_to": date.fromisoformat(s["effective_to"]),
                "reason_codes": tuple(s["reason_codes"]),
            }
        )
        for s in plan["asset_states"]
    )
    decisions = tuple(
        ResearchQuarantine(
            uuid.UUID(d["security_sid"]),
            date.fromisoformat(d["starts_on"]),
            datetime.fromisoformat(d["observed_at"]),
            tuple(d["evidence"]),
        )
        for d in plan["decisions"]
    )
    with engine.connect() as c:
        identities = {
            str(r[0]): str(r[1])
            for r in c.execute(text("SELECT listing_sid,security_sid FROM catalog.listing"))
        }
        membership = (
            c.execute(
                text(
                    "SELECT universe_definition_id,content_fingerprint,coverage_end "
                    "FROM data.membership_revision WHERE membership_revision_id=:id"
                ),
                dict(id=plan["membership_revision"]),
            )
            .mappings()
            .one()
        )
    if (
        str(membership["universe_definition_id"]) != str(old.universe_definition_id)
        or membership["content_fingerprint"] != member["content_fingerprint"]
        or membership["coverage_end"] < target
    ):
        raise ValueError("membership_evidence_changed")
    reader = DatasetRevisionReader(
        engine, data_contract_sha256=current_contract_component_sha256("data_contracts")
    )
    repo = V024BaselineRepository(engine)
    data_root = output / "asset-data"
    published_root = data_root / "research-continuous/shared"

    def read(revision, fingerprint, request=None):
        return reader.read(
            dataset_revision_id=revision,
            revision_fingerprint=fingerprint,
            data_root=data_root,
            request=request,
        ).frame

    if args.resume_policy:
        finalize(
            engine,
            output,
            reports,
            plan,
            old,
            new,
            states,
            decisions,
            args.resume_policy,
            activate=args.activate,
        )
        engine.dispose()
        return
    binding = old.binding("valuation_market")
    print("Reading immutable historical market panel", flush=True)
    history = read(binding.dataset_revision_id, binding.revision_fingerprint)
    history["listing_sid"] = history.listing_sid.astype(str)
    history["session_date"] = pd.to_datetime(history.session_date)
    columns = list(history.columns)
    groups = {str(k): g.copy() for k, g in history.groupby("listing_sid")}
    del history
    wanted = {
        str(s.listing_sid) for s in states if s.effective_to > old.coverage_end + timedelta(days=1)
    }
    target_by_security = {
        str(s.security_sid): str(s.listing_sid) for s in states if str(s.listing_sid) in wanted
    }
    recent_by_listing = {}
    input_refs = [
        RevisionInput(
            "dataset_revision",
            binding.dataset_revision_id,
            binding.revision_fingerprint,
            "prior_research",
            0,
        )
    ]
    for source in plan["sources"]:
        with engine.connect() as c:
            window = c.execute(
                text(
                    "SELECT coverage_start,coverage_end FROM data.dataset_revision "
                    "WHERE dataset_revision_id=:id"
                ),
                dict(id=source["revision"]),
            ).one()
        frame = read(
            uuid.UUID(source["revision"]),
            source["fingerprint"],
            DatasetReadRequest(
                start=max(old.coverage_end - timedelta(days=20), window[0]),
                end=min(target, window[1]),
            ),
        )
        frame["listing_sid"] = frame.listing_sid.astype(str)
        frame["session_date"] = pd.to_datetime(frame.session_date)
        for lid, rows in frame.groupby("listing_sid"):
            sid = identities.get(str(lid))
            if sid in target_by_security:
                recent_by_listing[str(lid)] = rows.copy()
        input_refs.append(
            RevisionInput(
                "dataset_revision",
                uuid.UUID(source["revision"]),
                source["fingerprint"],
                "accepted_production",
                len(input_refs),
            )
        )
    repairs = []
    for source, recent in sorted(recent_by_listing.items()):
        dest = target_by_security[identities[source]]
        if dest in groups:
            try:
                joined = append_verified_listing(
                    groups[dest], recent, security_by_listing=identities, source=source, target=dest
                )
            except ValueError as error:
                if str(error) != "listing_bridge_as_traded_prices_differ":
                    raise
                corrected, events = repair_truncated_split_coordinate(
                    groups[dest], recent, source, dest, identities
                )
                joined = append_verified_listing(
                    corrected, recent, security_by_listing=identities, source=source, target=dest
                )
                repairs.append(dict(listing_sid=dest, rows=len(corrected), events=events))
            groups[dest] = joined
        else:
            if source != dest or identities[source] != str(recent.security_sid.iloc[0]):
                raise ValueError("new_asset_identity_mismatch")
            groups[dest] = recent.copy()
    lake = DockerVolumeBlobStore()
    for record in json.loads((reports / "holding-tail-backfill-20260930.json").read_bytes())[
        "results"
    ]:
        with engine.connect() as c:
            snapshot = (
                c.execute(
                    text(
                        "SELECT content_hash,subject_key,fetched_at FROM data.source_snapshot "
                        "WHERE snapshot_id=:id"
                    ),
                    dict(id=record["snapshot_id"]),
                )
                .mappings()
                .one()
            )
            source_options = list(
                c.execute(
                    text(
                        "SELECT listing_sid FROM catalog.listing WHERE security_sid=:sid "
                        "AND venue_mic<>'UNRESOLVED'"
                    ),
                    dict(sid=snapshot["subject_key"]),
                ).scalars()
            )
        if len(source_options) != 1 or snapshot["fetched_at"] > cutoff:
            raise ValueError("holding_supplement_identity_or_cutoff_invalid")
        source = str(source_options[0])
        dest = target_by_security[snapshot["subject_key"]]
        bars, actions = parse_yahoo_facts(
            lake.read(snapshot["content_hash"]),
            listing_sid=source_options[0],
            symbol=record["symbol"],
            start=date.fromisoformat(record["requested_start"]),
            end_exclusive=date.fromisoformat(record["requested_end_exclusive"]),
        )
        fresh = canonical_from_facts(
            bars,
            actions,
            security_sid=snapshot["subject_key"],
            coordinate_through=target,
            source_as_of_at=snapshot["fetched_at"],
            source_fingerprint=snapshot["content_hash"],
        )
        groups[dest] = append_verified_listing(
            groups[dest], fresh, security_by_listing=identities, source=source, target=dest
        )
        input_refs.append(
            RevisionInput(
                "source_snapshot",
                uuid.UUID(record["snapshot_id"]),
                snapshot["content_hash"],
                "holding_tail",
                len(input_refs),
            )
        )
    market = pd.concat(groups.values(), ignore_index=True)
    del groups, recent_by_listing
    if market.duplicated(["listing_sid", "session_date"]).any():
        raise ValueError("assembled_market_duplicate")
    market = build_total_return_panel(
        market.set_index(["listing_sid", "session_date"]).sort_index()
    ).reset_index()
    market = market[columns]
    sessions = [
        s.session_date
        for s in XNYSCalendarGenerator()
        .generate(old.coverage_end + timedelta(days=1), target)
        .sessions
    ]
    coverage = audit_state_price_coverage(states, market, sessions, cutoff=old.coverage_end)
    if coverage["missing"]:
        raise ValueError("assembled_market_missing_valuation_days")
    print(f"Assembled {len(market)} rows; coverage passed; repairs={len(repairs)}", flush=True)
    policy = sha256_hexdigest(
        dict(
            plan=hashlib.sha256(plan_path.read_bytes()).hexdigest(),
            implementation=[
                hashlib.sha256(p.read_bytes()).hexdigest()
                for p in (
                    Path(__file__),
                    root / "src/style_rotation/data/ingestion/historical_prices.py",
                    root / "src/style_rotation/data/ingestion/listing_bridge.py",
                )
            ],
        )
    )
    (reports / "historical-market-assembly-20260930.json").write_text(
        json.dumps(
            dict(rows=len(market), repairs=repairs, coverage=coverage), default=str, indent=2
        ),
        encoding="utf-8",
    )
    bindings = []
    cache = {}
    published = []
    for prior in old.bindings:
        current = new.binding(prior.dataset_role)
        key = (prior.dataset_revision_id, current.dataset_revision_id)
        if key not in cache:
            with engine.connect() as c:
                meta = (
                    c.execute(
                        text(
                            "SELECT d.dataset_key AS domain,d.subject_identity,d.time_axis,"
                            "d.availability_axis,r.schema_fingerprint FROM data.dataset_revision r "
                            "JOIN data.dataset_definition d USING(dataset_key) "
                            "WHERE dataset_revision_id=:id"
                        ),
                        dict(id=current.dataset_revision_id),
                    )
                    .mappings()
                    .one()
                )
            refs = (
                tuple(input_refs)
                if prior.dataset_role == "valuation_market"
                else (
                    RevisionInput(
                        "dataset_revision",
                        prior.dataset_revision_id,
                        prior.revision_fingerprint,
                        "prior_research",
                        0,
                    ),
                    RevisionInput(
                        "dataset_revision",
                        current.dataset_revision_id,
                        current.revision_fingerprint,
                        "accepted_production",
                        1,
                    ),
                )
            )
            if prior.dataset_role == "valuation_market":
                frame = market
            else:
                before = read(prior.dataset_revision_id, prior.revision_fingerprint)
                after = read(current.dataset_revision_id, current.revision_fingerprint)
                if meta["domain"] == "market_daily_bar":
                    # Shared benchmark bindings may already extend beyond the
                    # stock pool cutoff; append only after the retained window.
                    before = before.loc[
                        pd.to_datetime(before.session_date).dt.date.le(old.coverage_end)
                    ]
                    frame = extend_market_history(before, after, old.coverage_end, target, sessions)
                else:
                    frame = pd.concat([before, after], ignore_index=True).drop_duplicates(
                        [meta["subject_identity"], meta["time_axis"]], keep="last"
                    )
            axes = [meta["subject_identity"], meta["time_axis"]]
            frame = frame.loc[pd.to_datetime(frame[meta["time_axis"]]).dt.date.le(target)]
            generation = sha256_hexdigest(
                dict(policy=policy, role=prior.dataset_role, inputs=[asdict(i) for i in refs])
            )
            manifest = publish_dataset_revision(
                object_root=published_root / "objects",
                manifest_root=published_root / "manifests",
                dataset_key=prior.dataset_key,
                domain=meta["domain"],
                subject_identity=axes[0],
                time_axis=axes[1],
                availability_axis=meta["availability_axis"],
                frame=frame.set_index(axes),
                generation_fingerprint=generation,
                schema_fingerprint=meta["schema_fingerprint"],
                cleaning_version_fingerprint=policy,
                source_identity_by_subject={
                    str(s): tuple(i.input_fingerprint for i in refs)
                    for s in frame[axes[0]].unique()
                },
            )
            quality = assess_dataset_revision(manifest=manifest, frame=frame)
            if quality.blocker_count:
                raise ValueError("historical_dataset_quality_blocked:" + str(quality.findings[:3]))
            revision = repo.publish_dataset_revision(
                manifest, knowledge_cutoff_at=cutoff, inputs=refs
            )
            register_location(
                engine,
                data_root,
                revision,
                manifest.revision_fingerprint,
                published_root / "manifests" / (manifest.revision_fingerprint + ".json"),
            )
            assessment = DatasetAssessment(
                uuid.uuid5(
                    uuid.NAMESPACE_URL, "historical-reviewed:" + manifest.revision_fingerprint
                ),
                revision,
                "research_backtest",
                "historical_reviewed_v030",
                generation,
                "passed",
                0,
                {"quality": asdict(quality)},
                {"retrospective_reconstruction": True},
                cutoff,
            )
            repo.record_dataset_assessment(assessment)
            cache[key] = revision, assessment
            published.append(
                dict(
                    role=prior.dataset_role,
                    revision=str(revision),
                    fingerprint=manifest.revision_fingerprint,
                    rows=len(frame),
                    warnings=quality.warning_count,
                )
            )
            print("Qualified " + prior.dataset_role, flush=True)
        revision, assessment = cache[key]
        bindings.append(
            ResearchAssetBinding(
                prior.dataset_role,
                prior.data_category,
                prior.dataset_key,
                revision,
                assessment.quality_assessment_id,
            )
        )
    finalize(
        engine, output, reports, plan, old, new, states, decisions, policy, activate=args.activate
    )
    engine.dispose()


def finalize(engine, output, reports, plan, old, new, states, decisions, policy, *, activate):
    """Resume exact qualified inputs without recomputing or copying history."""
    repo = V024BaselineRepository(engine)
    cutoff = datetime.fromisoformat(plan["checked_at"])
    target = date.fromisoformat(plan["target"])
    assembly = json.loads((reports / "historical-market-assembly-20260930.json").read_bytes())
    if assembly["coverage"]["missing"]:
        raise ValueError("historical_assembly_incomplete")
    bindings = []
    datasets = []
    with engine.connect() as c:
        for prior in old.bindings:
            rows = list(
                c.execute(
                    text(
                        "SELECT r.dataset_revision_id,r.revision_fingerprint,r.row_count,"
                        "r.coverage_end,q.quality_assessment_id FROM data.dataset_revision r "
                        "JOIN data.dataset_quality_assessment q USING(dataset_revision_id) "
                        "JOIN data.dataset_revision_input i USING(dataset_revision_id) "
                        "WHERE r.cleaning_fingerprint=:policy AND r.knowledge_cutoff_at=:cutoff "
                        "AND q.policy_key='historical_reviewed_v030' AND q.blocker_count=0 "
                        "AND i.input_kind='dataset_revision' AND i.input_id=:prior "
                        "AND i.role='prior_research'"
                    ),
                    dict(policy=policy, cutoff=cutoff, prior=prior.dataset_revision_id),
                ).mappings()
            )
            if len(rows) != 1:
                raise ValueError(
                    "historical_resume_requires_exact_qualified_binding:" + prior.dataset_role
                )
            row = rows[0]
            bindings.append(
                ResearchAssetBinding(
                    prior.dataset_role,
                    prior.data_category,
                    prior.dataset_key,
                    row["dataset_revision_id"],
                    row["quality_assessment_id"],
                )
            )
            datasets.append(
                dict(
                    role=prior.dataset_role,
                    revision=str(row["dataset_revision_id"]),
                    fingerprint=row["revision_fingerprint"],
                    rows=row["row_count"],
                    through=str(row["coverage_end"]),
                )
            )
    valuation = next(d for d in datasets if d["role"] == "valuation_market")
    tail = (
        DatasetRevisionReader(
            engine, data_contract_sha256=current_contract_component_sha256("data_contracts")
        )
        .read(
            dataset_revision_id=uuid.UUID(valuation["revision"]),
            revision_fingerprint=valuation["fingerprint"],
            data_root=output / "asset-data",
            request=DatasetReadRequest(
                start=old.coverage_end - timedelta(days=20),
                end=target,
                columns=("listing_sid", "session_date", "close_as_traded"),
            ),
        )
        .frame
    )
    sessions = [
        s.session_date
        for s in XNYSCalendarGenerator()
        .generate(old.coverage_end + timedelta(days=1), target)
        .sessions
    ]
    checked = audit_state_price_coverage(states, tail, sessions, cutoff=old.coverage_end)
    if checked != assembly["coverage"]:
        raise ValueError("persisted_market_coverage_differs_from_plan")
    publication = publish_quarantined_research_pool(
        repo,
        decisions=decisions,
        universe_definition_id=old.universe_definition_id,
        membership_revision_id=uuid.UUID(plan["membership_revision"]),
        bindings=tuple(bindings),
        asset_states=states,
        knowledge_cutoff_at=cutoff,
        coverage_start=old.coverage_start,
        coverage_end=target,
        activation_channel=PRODUCTION_LANES["us_stock_sp500"].research_source_channel,
        disclosure_document=dict(
            pool_display_name=old.display_name,
            prior_release=str(old.asset_pool_revision_id),
            historical_membership_reviewed=True,
            provider_pit_claim=False,
            plan_fingerprint=policy,
            historical_price_basis_repairs=assembly["repairs"],
            tail_valuation_coverage=assembly["coverage"],
            historical_results_unchanged=False,
            production_fact_release=str(new.asset_pool_revision_id),
        ),
    )
    # Consumer resolution must pass before making this the candidate head.
    AssetPoolService(engine).resolve(
        profile="research_backtest",
        activation_channel=PRODUCTION_LANES["us_stock_sp500"].research_source_channel,
        asset_pool_revision_id=publication.asset_pool_revision_id,
    )
    generation = None
    if activate:
        generation = repo.compare_and_swap_asset_pool_head(
            usage_profile="research_backtest",
            activation_channel=PRODUCTION_LANES["us_stock_sp500"].research_source_channel,
            asset_pool_revision_id=publication.asset_pool_revision_id,
            expected_generation=old.head_generation,
            activated_at=datetime.now(UTC),
        )
    result = dict(
        revision=str(publication.asset_pool_revision_id),
        through=str(target),
        reused=publication.reused,
        datasets=datasets,
        activated=activate,
        generation=generation,
        repairs=assembly["repairs"],
        materialization_policy=policy,
    )
    (reports / "historical-release-20260930.json").write_text(
        json.dumps(result, default=str, indent=2), encoding="utf-8"
    )
    print(json.dumps(result, default=str), flush=True)


if __name__ == "__main__":
    main()
