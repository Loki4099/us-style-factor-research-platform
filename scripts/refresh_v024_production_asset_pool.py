"""Build and atomically activate one v0.24 production-current Asset Pool lane."""

from __future__ import annotations

import argparse
import json
import logging
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from sqlalchemy import and_, or_, select, text

from style_rotation.config.runtime_release import runtime_contract_release
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.baseline import (
    DatasetAssessment,
    ProductionEligibilityRow,
    ResearchAssetBinding,
    RevisionInput,
    V024BaselineRepository,
)
from style_rotation.data.calendar import XNYSCalendarGenerator, XSHGCalendarGenerator
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.current_membership import (
    CURRENT_MEMBERSHIP_MAX_AGE_CALENDAR_DAYS,
    CURRENT_MEMBERSHIP_PARSER_POLICY,
    NASDAQ_LISTED_URL,
    OTHER_LISTED_URL,
    STATE_STREET_SPY_HOLDINGS_URL,
    CurrentMembershipPublication,
    CurrentSp500MembershipRepository,
    PublicEvidenceUnavailableError,
    fetch_public_evidence,
    parse_current_sp500_evidence,
)
from style_rotation.data.etf.acquisition import DirectYahooChartAdapter
from style_rotation.data.production import (
    PRODUCTION_LANES,
    ProductionLane,
    ProductionRefreshPlan,
    ProductionRefreshSubject,
    assess_production_market_revision,
    build_production_refresh_plan,
    latest_safe_completed_session,
)
from style_rotation.data.production_repository import V024ProductionRefreshRepository
from style_rotation.data.refresh.cleaning import (
    build_total_return_panel,
    clean_yahoo_chart_payload,
    merge_canonical_increment,
)
from style_rotation.data.refresh.cn_sina import (
    AkshareSinaDailySeriesProvider,
    clean_akshare_sina_payload,
)
from style_rotation.data.refresh.contracts import load_daily_refresh_policy
from style_rotation.data.refresh.planning import (
    ProviderFetchRequest,
    ProviderRawResponse,
    provider_request,
)
from style_rotation.data.refresh.providers import YahooDailySeriesProvider
from style_rotation.data.refresh.raw_snapshot import DailyRawSnapshotService
from style_rotation.data.revision.contracts import (
    DatasetRevisionManifest,
    load_dataset_revision_manifest,
    publish_dataset_revision,
    publish_market_daily_revision,
    resolve_dataset_revision,
)
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.persistence.v024_schema import V024_METADATA

_HEAD = V024_METADATA.tables["data.asset_pool_head"]
_RELEASE = V024_METADATA.tables["data.asset_pool_release"]
_BINDING = V024_METADATA.tables["data.asset_pool_data_binding"]
_REVISION = V024_METADATA.tables["data.dataset_revision"]
_QUALITY = V024_METADATA.tables["data.dataset_quality_assessment"]
_MEMBERSHIP_REVISION = V024_METADATA.tables["data.membership_revision"]
_MEMBERSHIP = V024_METADATA.tables["data.universe_membership_interval"]
_UNIVERSE = V024_METADATA.tables["catalog.universe_definition"]
_SECURITY = V024_METADATA.tables["catalog.security"]
_LISTING = V024_METADATA.tables["catalog.listing"]
_IDENTIFIER = V024_METADATA.tables["catalog.identifier_interval"]

_CONTRACT_RELEASE_SHA256 = runtime_contract_release().sha256
_DATA_CONTRACT_SHA256 = runtime_contract_release().component_sha256("data_contracts")
_MARKET_CLEANING_FINGERPRINT = sha256_hexdigest(
    {
        "contract": "MigratoryBird-v0.24.system_forward_total_return_ohlc",
        "provider_coordinate": "provider_split_normalized_ohlcv",
        "distributions": ["cash_dividend", "capital_gain_distribution"],
        "provider_adjusted_close": "evidence_only",
        "coordinate_anchor": "first_clean_session_in_ten_session_prebuffer",
        "base_session_actions": "preserved_anchor_not_realized.v1",
        "invalid_provider_ohlc": "exclude_observation_no_fill_or_repair",
        "increment": "ten_session_overlap_with_full_window_rebase_fallback",
    }
)
_CN_MARKET_CLEANING_FINGERPRINT = sha256_hexdigest(
    {
        "contract": "MigratoryBird-v0.24.system_forward_total_return_ohlc",
        "provider": "akshare_sina",
        "provider_coordinate": "sina_raw_ohlcv_plus_hfq_action_evidence",
        "split_normalization": "raw_price_times_s; raw_volume_divided_by_s",
        "cash_distribution": "positive_increment_of_cumulative_u",
        "provider_hfq_price": "never_published",
        "source_range": "capture_full_history_then_publish_completed_bound_sessions",
        "publication_coordinate": "rebase_after_bound_window_selection",
        "base_session_actions": "preserved_anchor_not_realized.v1",
        "reviewed_actions": "cn_official_actions.v1",
    }
)


def main(
    argv: list[str] | None = None,
    *,
    snapshot_factory=None,
    provider_factory=None,
    normalized_observer=None,
    run_observer=None,
    allow_member_observation_failure=False,
    recheck_current=False,
) -> int:
    arguments = _parser().parse_args(argv)
    now = arguments.now or datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("--now must include a timezone")
    engine = create_postgres_engine(arguments.database_url)
    lane = PRODUCTION_LANES[arguments.lane]
    output_root = (arguments.object_root / arguments.lane).resolve()
    calendar_root = (
        arguments.object_root / "shared" / f"{lane.market_key.lower()}-calendar"
    ).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    calendar_root.mkdir(parents=True, exist_ok=True)
    repository = V024BaselineRepository(engine)
    operations = V024ProductionRefreshRepository(engine)
    try:
        catalog_path = runtime_contract_release().component_path("data_contracts")
        catalog = DataContractsCatalog.model_validate_json(catalog_path.read_text(encoding="utf-8"))
        repository.register_dataset_definitions(
            catalog,
            contract_release_sha256=_CONTRACT_RELEASE_SHA256,
            data_contract_sha256=_DATA_CONTRACT_SHA256,
        )
        target_session, generated_calendar = _target_calendar(
            now,
            arguments.target_session,
            market_key=lane.market_key,
            history_start=arguments.history_start,
        )
        context = _resolve_lane_context(engine, arguments.lane)
        prior_membership = context["membership_revision_id"]
        prior_references = {
            k: v["dataset_revision_id"] for k, v in context["shared_research_bindings"].items()
        }
        candidate_member_current = True
        if (
            arguments.lane == "us_stock_sp500"
            and engine.url.database == "style_rotation_v030_candidate"
        ):
            with engine.connect() as c:
                observed = (
                    c.execute(
                        select(
                            _MEMBERSHIP_REVISION.c.coverage_end,
                            _MEMBERSHIP_REVISION.c.disclosure_document,
                        ).where(
                            _MEMBERSHIP_REVISION.c.membership_revision_id
                            == context["membership_revision_id"]
                        )
                    )
                    .mappings()
                    .one_or_none()
                )
            candidate_member_current = (
                observed is not None
                and observed["coverage_end"] >= target_session
                and observed["disclosure_document"].get("parser_policy")
                == CURRENT_MEMBERSHIP_PARSER_POLICY
            )
        if (
            not recheck_current
            and candidate_member_current
            and context.get("production_coverage_end") is not None
            and (
                context["production_coverage_end"] >= target_session
                and (
                    arguments.history_start is None
                    or context["production_coverage_start"] <= arguments.history_start
                )
            )
        ):
            print(
                json.dumps(
                    {
                        "status": "already_current",
                        "lane": arguments.lane,
                        "activation_channel": lane.activation_channel,
                        "target_session": target_session.isoformat(),
                        "head_generation": context["production_head_generation"],
                        "network_request_count": 0,
                    },
                    sort_keys=True,
                )
            )
            return 0
        if arguments.lane == "us_stock_sp500":
            membership_repository = CurrentSp500MembershipRepository(engine)
            current_membership = membership_repository.find(
                target_session,
                require_current_policy=engine.url.database == "style_rotation_v030_candidate",
            )
            if (
                current_membership is None
                or recheck_current
                or (
                    engine.url.database == "style_rotation_v030_candidate"
                    and current_membership.coverage_end < target_session
                )
            ) and not arguments.dry_run:
                try:
                    current_membership = _refresh_current_stock_membership(
                        engine,
                        target_session=target_session,
                        requested_at=now,
                        raw_root=output_root / "membership-raw",
                        user_agent=arguments.evidence_user_agent,
                        snapshot_factory=snapshot_factory,
                    )
                except (ValueError, PublicEvidenceUnavailableError) as error:
                    if not (
                        allow_member_observation_failure
                        and engine.url.database == "style_rotation_v030_candidate"
                    ):
                        raise
                    # Preserve the prior observed list solely as an acquisition universe.
                    # Canonical membership remains independently dated and is never extended here.
                    current_membership = None
                    context["independent_asset_acquisition"] = True
                    context["member_observation_pending"] = type(error).__name__
                    print(
                        json.dumps(
                            {
                                "status": "member_observation_pending_prices_continue",
                                "reason": type(error).__name__,
                            }
                        ),
                        flush=True,
                    )
            if current_membership is not None:
                _bind_current_membership(context, current_membership)
        preflight = _preflight_context(
            context,
            lane_key=arguments.lane,
            target_session=target_session,
        )
        if preflight:
            result = {
                "status": "blocked_before_network",
                "lane": arguments.lane,
                "activation_channel": lane.activation_channel,
                "target_session": target_session.isoformat(),
                "blockers": preflight,
                "last_good_head_retained": True,
            }
            print(json.dumps(result, sort_keys=True))
            return 2
        if lane.market_key == "US" and not arguments.dry_run:
            context["shared_research_bindings"]["treasury_3mo"] = _refresh_shared_rate_if_stale(
                context["shared_research_bindings"]["treasury_3mo"],
                target_session=target_session,
                database_url=arguments.database_url,
                object_root=arguments.object_root,
                contract_path=catalog_path,
            )
        refresh_policy = load_daily_refresh_policy(lane.market_key)
        asset_history_retention = refresh_policy.production_history_retention_sessions
        if arguments.history_start is not None:
            asset_history_retention = max(
                asset_history_retention,
                sum(
                    arguments.history_start <= item.session_date <= target_session
                    for item in generated_calendar.sessions
                ),
            )
        calendar_manifest, calendar_revision_id, calendar_assessment = _publish_calendar(
            repository,
            context=context,
            generated=generated_calendar,
            target_session=target_session,
            asset_history_retention_sessions=asset_history_retention,
            output_root=calendar_root,
            data_root=arguments.object_root.resolve().parent,
        )
        subjects = _subjects(
            engine,
            context=context,
            lane_key=arguments.lane,
            target_session=target_session,
        )
        provider = (provider_factory or _provider)(lane.market_key)
        cleaning_fingerprint = (
            _CN_MARKET_CLEANING_FINGERPRINT
            if lane.market_key == "CN"
            else _MARKET_CLEANING_FINGERPRINT
        )
        plan = build_production_refresh_plan(
            lane=arguments.lane,
            universe_definition_id=context["universe_definition_id"],
            membership_revision_id=context["membership_revision_id"],
            target_session=target_session,
            calendar_sessions=tuple(item.session_date for item in generated_calendar.sessions),
            asset_history_retention_sessions=asset_history_retention,
            subjects=subjects,
            provider_contract_fingerprint=provider.contract_fingerprint,
            cleaning_fingerprint=cleaning_fingerprint,
            calendar_revision_fingerprint=calendar_manifest.revision_fingerprint,
            parent_market_revision_fingerprint=context.get("parent_market_fingerprint"),
            expected_head_generation=context.get("production_head_generation"),
            knowledge_cutoff_at=now,
        )
        from style_rotation.data.reviewed_gaps import load_reviewed_history_states

        reviewed_history_states = load_reviewed_history_states(engine, plan)
        if arguments.dry_run:
            result = {
                "status": "dry_run",
                "lane": plan.lane,
                "activation_channel": plan.activation_channel,
                "target_session": plan.target_session.isoformat(),
                "subject_count": len(plan.subjects),
                "asset_history_retention_sessions": len(plan.asset_history_sessions),
                "acquisition_start": plan.acquisition_start.isoformat(),
                "plan_fingerprint": plan.fingerprint,
                "network_request_count": 0,
                "database_activation": False,
            }
            print(json.dumps(result, sort_keys=True))
            return 0

        run = operations.claim(
            operations.plan(plan, requested_at=now).run_id,
            worker_key=arguments.worker_key,
        )
        if run_observer is not None:
            run_observer(run)
        parent_manifest, parent_frame = _load_parent_market(
            context=context,
            output_root=output_root,
        )
        # A changed cleaner must reparse raw history once. Combining an old
        # cleaned prefix with a new cleaner would perpetuate lost base events.
        if (
            parent_manifest is not None
            and parent_manifest.cleaning_version_fingerprint != plan.cleaning_fingerprint
        ):
            parent_frame = None
        try:
            canonical, snapshot_rows, acquisition_stats = _acquire_and_clean(
                plan,
                engine=engine,
                provider=provider,
                operations=operations,
                run=run,
                raw_root=output_root / "raw",
                parent_frame=parent_frame,
                max_workers=arguments.max_workers,
                snapshot_factory=snapshot_factory,
                normalized_observer=normalized_observer,
            )
            references_unchanged = prior_references == {
                k: v["dataset_revision_id"] for k, v in context["shared_research_bindings"].items()
            }
            if (
                recheck_current
                and context.get("production_coverage_end") == target_session
                and _same_membership_facts(
                    engine, prior_membership, context["membership_revision_id"]
                )
                and references_unchanged
                and _same_market_facts(parent_frame, canonical)
            ):
                result = {
                    "status": "rechecked_unchanged",
                    "lane": plan.lane,
                    "target_session": str(target_session),
                    "refresh": acquisition_stats,
                    "member_observation_pending": context.get("member_observation_pending"),
                }
                operations.complete(run, summary_document=result, knowledge_cutoff_at=now)
                print(json.dumps(result, sort_keys=True))
                return 0
            snapshot_rows.sort(
                key=lambda item: (str(item["listing_sid"]), str(item["snapshot_id"]))
            )
            source_by_listing = _source_fingerprints(
                plan,
                snapshot_rows=snapshot_rows,
                parent_manifest=parent_manifest,
            )
            market_manifest = publish_market_daily_revision(
                object_root=output_root / "objects",
                manifest_root=output_root / "manifests",
                dataset_key="market_daily_bar",
                frame=canonical,
                generation_fingerprint=plan.fingerprint,
                schema_fingerprint=sha256_hexdigest(
                    next(
                        item for item in catalog.datasets if item.key == "market_daily_bar"
                    ).model_dump(mode="json")
                ),
                cleaning_version_fingerprint=plan.cleaning_fingerprint,
                source_identity_by_subject=source_by_listing,
                parent=parent_manifest,
            )
            revision_inputs = tuple(
                RevisionInput(
                    input_kind="source_snapshot",
                    input_id=item["snapshot_id"],
                    input_fingerprint=item["payload_hash"],
                    role=f"provider_snapshot_{ordinal:04d}",
                    ordinal=ordinal,
                )
                for ordinal, item in enumerate(snapshot_rows)
            )
            if context.get("parent_market_revision_id") is not None:
                revision_inputs += (
                    RevisionInput(
                        input_kind="dataset_revision",
                        input_id=context["parent_market_revision_id"],
                        input_fingerprint=context["parent_market_fingerprint"],
                        role="production_parent_revision",
                        ordinal=len(revision_inputs),
                    ),
                )
            knowledge_cutoff = max(item["fetched_at"] for item in snapshot_rows)
            market_revision_id = repository.publish_dataset_revision(
                market_manifest,
                knowledge_cutoff_at=knowledge_cutoff,
                inputs=revision_inputs,
            )
            from style_rotation.data.ingestion.research import register_location

            register_location(
                engine,
                arguments.object_root.resolve().parent,
                market_revision_id,
                market_manifest.revision_fingerprint,
                output_root / "manifests" / (market_manifest.revision_fingerprint + ".json"),
            )
            quality_report = assess_production_market_revision(
                plan=plan,
                manifest=market_manifest,
                frame=canonical.reset_index(),
                reviewed_history_states=reviewed_history_states,
            )
            market_assessment = _market_assessment(
                market_revision_id,
                quality_report=quality_report,
                plan=plan,
                assessed_at=knowledge_cutoff,
            )
            repository.record_dataset_assessment(market_assessment)
            if quality_report.status != "passed":
                operations.fail(
                    run,
                    failure_code="production_quality_blocked",
                    failure_document={
                        "blocker_count": quality_report.blocker_count,
                        "findings": _json_document(
                            [asdict(item) for item in quality_report.findings]
                        ),
                        "last_good_head_retained": True,
                    },
                )
                print(
                    json.dumps(
                        {
                            "status": "blocked_after_quality",
                            "lane": plan.lane,
                            "blocker_count": quality_report.blocker_count,
                            "last_good_head_retained": True,
                        },
                        default=str,
                        sort_keys=True,
                    )
                )
                return 2
            listings_by_id = {s.listing_sid: s for s in plan.subjects}
            for item in snapshot_rows:
                operations.publish_provider_symbol_interval(
                    run,
                    security_sid=item["security_sid"],
                    listing_sid=item["listing_sid"],
                    provider_key=plan.subjects[0].provider_key,
                    provider_symbol=item["provider_symbol"],
                    # Current listing evidence cannot assert that a transferred
                    # symbol used its new venue before that listing existed.
                    first_evidenced_session=max(
                        plan.acquisition_start,
                        listings_by_id[item["listing_sid"]].listing_valid_from,
                    ),
                    through_session=plan.target_session,
                    source_payload_hash=item["payload_hash"],
                )
            lane_contains_benchmark = plan.lane in {
                "us_etf_exact20",
                "cn_etf_style9_plus_star1",
            }
            benchmark_revision_id = (
                market_revision_id
                if lane_contains_benchmark
                else context["benchmark_market_revision_id"]
            )
            benchmark_assessment_id = (
                market_assessment.quality_assessment_id
                if lane_contains_benchmark
                else context["benchmark_quality_assessment_id"]
            )
            shared_rate_assessment_id: uuid.UUID | None = None
            if plan.market_key == "US":
                shared_rate_assessment_id = _assess_shared_production_rate(
                    repository,
                    context["shared_research_bindings"]["treasury_3mo"],
                    target_session=plan.target_session,
                    assessed_at=knowledge_cutoff,
                )
            bindings = [
                ResearchAssetBinding(
                    dataset_role="calendar",
                    data_category="trading_calendar_session",
                    dataset_key="calendar_session",
                    dataset_revision_id=calendar_revision_id,
                    quality_assessment_id=calendar_assessment.quality_assessment_id,
                ),
                ResearchAssetBinding(
                    dataset_role="valuation_market",
                    data_category="daily_ohlcv_market_bar",
                    dataset_key="market_daily_bar",
                    dataset_revision_id=market_revision_id,
                    quality_assessment_id=market_assessment.quality_assessment_id,
                ),
                ResearchAssetBinding(
                    dataset_role="benchmark_market",
                    data_category="daily_ohlcv_market_bar",
                    dataset_key="market_daily_bar",
                    dataset_revision_id=benchmark_revision_id,
                    quality_assessment_id=benchmark_assessment_id,
                ),
            ]
            if plan.market_key == "US":
                shared_rates = context["shared_research_bindings"]["treasury_3mo"]
                bindings.extend(
                    (
                        ResearchAssetBinding(
                            dataset_role="equal_weight_benchmark",
                            data_category="daily_ohlcv_market_bar",
                            dataset_key="market_daily_bar",
                            dataset_revision_id=benchmark_revision_id,
                            quality_assessment_id=benchmark_assessment_id,
                        ),
                        ResearchAssetBinding(
                            dataset_role="treasury_3mo",
                            data_category="rate_observation",
                            dataset_key="reference_rate_observation",
                            dataset_revision_id=shared_rates["dataset_revision_id"],
                            quality_assessment_id=shared_rate_assessment_id,
                        ),
                    )
                )
            # Price publication owns only these roles. Independently refreshed
            # references must survive the new binding set and retain their dates.
            from style_rotation.data.reference_publication import preserve_references

            bindings = preserve_references(engine, lane.activation_channel, bindings)
            publication = repository.publish_production_asset_pool(
                universe_definition_id=plan.universe_definition_id,
                membership_revision_id=plan.membership_revision_id,
                bindings=tuple(bindings),
                eligibility=tuple(
                    ProductionEligibilityRow(**asdict(item)) for item in quality_report.eligibility
                ),
                observed_at=knowledge_cutoff,
                knowledge_cutoff_at=knowledge_cutoff,
                coverage_start=plan.acquisition_start,
                coverage_end=plan.target_session,
                disclosure_document={
                    "lane": plan.lane,
                    "market_key": plan.market_key,
                    "instrument_family": plan.instrument_family,
                    "asset_history_retention_sessions": len(plan.asset_history_sessions),
                    "provider_adjusted_close": (
                        "evidence_only" if plan.market_key == "US" else "not_used"
                    ),
                    "price_semantics": "system_forward_cumulative_total_return_ohlc",
                    "refresh": acquisition_stats,
                    "eligibility": _eligibility_disclosure(quality_report.eligibility),
                    "excluded_security_semantics": (
                        "current_member_retained_in_snapshot_but_absent_from_downstream_output"
                    ),
                    "partial_refresh_activation": "forbidden",
                },
                activation_channel=plan.activation_channel,
            )
            generation = repository.compare_and_swap_asset_pool_head(
                usage_profile="production_current",
                activation_channel=plan.activation_channel,
                asset_pool_revision_id=publication.asset_pool_revision_id,
                expected_generation=plan.expected_head_generation,
                activated_at=knowledge_cutoff,
            )
            result = {
                "status": "production_asset_pool_active",
                "lane": plan.lane,
                "activation_channel": plan.activation_channel,
                "target_session": plan.target_session.isoformat(),
                "subject_count": len(plan.subjects),
                "market_revision_id": str(market_revision_id),
                "calendar_revision_id": str(calendar_revision_id),
                "asset_pool_revision_id": str(publication.asset_pool_revision_id),
                "quality_gate_id": str(publication.quality_gate_id),
                "head_generation": generation,
                "asset_history_retention_sessions": len(plan.asset_history_sessions),
                "refresh": acquisition_stats,
                "membership_count": context.get("current_membership_count"),
                "member_observation_pending": context.get("member_observation_pending"),
                "member_observation_through": str(context["membership_coverage_end"]),
                "acquisition_scope_is_not_new_membership_evidence": bool(
                    context.get("independent_asset_acquisition", False)
                ),
                "eligibility": _eligibility_disclosure(quality_report.eligibility),
            }
            operations.complete(
                run,
                summary_document=result,
                knowledge_cutoff_at=knowledge_cutoff,
            )
            acceptance_name = f"{plan.lane}-production-acceptance.v0.24.json"
            _write_json(output_root / acceptance_name, result)
            print(json.dumps(result, sort_keys=True))
            return 0
        except Exception as error:
            with suppress(ValueError):
                operations.fail(
                    run,
                    failure_code="production_refresh_failed",
                    failure_document={
                        "error_type": type(error).__name__,
                        "message": str(error),
                        "last_good_head_retained": True,
                    },
                )
            raise
    finally:
        engine.dispose()


def _same_market_facts(previous, current):
    """Retain the admitted head when a scheduled source recheck changes no facts."""
    if previous is None or set(previous.columns) != set(current.columns):
        return False
    # Raw observations are retained separately. Their acquisition metadata must
    # not invalidate identical prices, volumes or corporate-action facts.
    provenance = ["source_as_of_at", "source_row_fingerprint"]
    left = previous.drop(columns=provenance, errors="ignore").sort_index().sort_index(axis=1)
    right = current.drop(columns=provenance, errors="ignore").sort_index().sort_index(axis=1)
    return left.equals(right)


def _same_membership_facts(engine, previous, current):
    if previous == current:
        return True
    with engine.connect() as connection:
        documents = []
        for revision in (previous, current):
            header = (
                connection.execute(
                    select(
                        _MEMBERSHIP_REVISION.c.universe_definition_id,
                        _MEMBERSHIP_REVISION.c.coverage_start,
                        _MEMBERSHIP_REVISION.c.coverage_end,
                        _MEMBERSHIP_REVISION.c.disclosure_document,
                    ).where(_MEMBERSHIP_REVISION.c.membership_revision_id == revision)
                )
                .mappings()
                .one()
            )
            # Only equivalent observations under the same parser are reusable.
            policy = header["disclosure_document"].get("parser_policy")
            if policy != CURRENT_MEMBERSHIP_PARSER_POLICY:
                return False
            members = tuple(
                connection.execute(
                    select(
                        _MEMBERSHIP.c.security_sid,
                        _MEMBERSHIP.c.effective_from,
                        _MEMBERSHIP.c.effective_to,
                    )
                    .where(_MEMBERSHIP.c.membership_revision_id == revision)
                    .order_by(_MEMBERSHIP.c.security_sid, _MEMBERSHIP.c.effective_from)
                ).all()
            )
            documents.append(
                (
                    header["universe_definition_id"],
                    header["coverage_start"],
                    header["coverage_end"],
                    policy,
                    members,
                )
            )
        return bool(documents[0][-1]) and documents[0] == documents[1]


def _refresh_current_stock_membership(
    engine: Any,
    *,
    target_session: date,
    requested_at: datetime,
    raw_root: Path,
    user_agent: str,
    snapshot_factory=None,
) -> CurrentMembershipPublication:
    repository = CurrentSp500MembershipRepository(engine)
    scope_artifact_id, evidence_run_id = repository.ensure_scope_artifact(
        target_session=target_session,
        requested_at=requested_at,
    )
    state_street = fetch_public_evidence(
        provider_key="state_street_spy",
        url=STATE_STREET_SPY_HOLDINGS_URL,
        series_key="sp500_current_membership_proxy",
        user_agent=user_agent,
    )
    nasdaq_listed = fetch_public_evidence(
        provider_key="nasdaq_trader",
        url=NASDAQ_LISTED_URL,
        series_key="us_current_nasdaq_listed_directory",
        user_agent=user_agent,
    )
    other_listed = fetch_public_evidence(
        provider_key="nasdaq_trader",
        url=OTHER_LISTED_URL,
        series_key="us_current_other_exchange_listed_directory",
        user_agent=user_agent,
    )
    snapshot_service = (snapshot_factory or DailyRawSnapshotService)(engine, object_root=raw_root)
    state_street_request = _evidence_request(
        subject_key=repository.universe_key,
        provider_symbol="SPY",
        target_session=target_session,
        source_url=STATE_STREET_SPY_HOLDINGS_URL,
    )
    state_street_publication = snapshot_service.publish(
        run_id=evidence_run_id,
        provider_key="state_street_spy",
        request=state_street_request,
        response=state_street,
        scope_artifact_id=scope_artifact_id,
        subject_identity="universe_key",
    )
    nasdaq_request = _evidence_request(
        subject_key="us_nasdaq_listing_directory",
        provider_symbol="NASDAQ_LISTED_DIRECTORY",
        target_session=target_session,
        source_url=NASDAQ_LISTED_URL,
    )
    nasdaq_publication = snapshot_service.publish(
        run_id=evidence_run_id,
        provider_key="nasdaq_trader",
        request=nasdaq_request,
        response=nasdaq_listed,
        scope_artifact_id=scope_artifact_id,
        subject_identity="exchange_directory",
    )
    other_request = _evidence_request(
        subject_key="us_other_listing_directory",
        provider_symbol="OTHER_LISTED_DIRECTORY",
        target_session=target_session,
        source_url=OTHER_LISTED_URL,
    )
    other_publication = snapshot_service.publish(
        run_id=evidence_run_id,
        provider_key="nasdaq_trader",
        request=other_request,
        response=other_listed,
        scope_artifact_id=scope_artifact_id,
        subject_identity="exchange_directory",
    )
    evidence = parse_current_sp500_evidence(
        state_street.payload,
        nasdaq_listed.payload,
        other_listed.payload,
        target_session=target_session,
        knowledge_cutoff_at=max(
            state_street.fetched_at,
            nasdaq_listed.fetched_at,
            other_listed.fetched_at,
        ),
    )
    return repository.publish(
        evidence,
        state_street_snapshot_id=state_street_publication.snapshot_id,
        nasdaq_listed_snapshot_id=nasdaq_publication.snapshot_id,
        other_listed_snapshot_id=other_publication.snapshot_id,
    )


def _evidence_request(
    *,
    subject_key: str,
    provider_symbol: str,
    target_session: date,
    source_url: str,
) -> ProviderFetchRequest:
    document = {
        "subject_key": subject_key,
        "provider_symbol": provider_symbol,
        "target_session": target_session,
        "source_url": source_url,
    }
    return ProviderFetchRequest(
        subject_key=subject_key,
        provider_symbol=provider_symbol,
        start=target_session,
        end_exclusive=target_session + timedelta(days=1),
        request_fingerprint=sha256_hexdigest(document),
    )


def _bind_current_membership(
    context: dict[str, Any], publication: CurrentMembershipPublication
) -> None:
    context.update(
        {
            "universe_definition_id": publication.universe_definition_id,
            "membership_revision_id": publication.membership_revision_id,
            "membership_mode": "current_snapshot",
            "membership_coverage_end": publication.coverage_end,
            "membership_knowledge_cutoff_at": publication.knowledge_cutoff_at,
            "current_membership_count": publication.membership_count,
            "listing_observed_session": publication.listing_observed_session
            or publication.coverage_end,
        }
    )


def _resolve_lane_context(engine: Any, lane_key: ProductionLane) -> dict[str, Any]:
    lane = PRODUCTION_LANES[lane_key]
    with engine.connect() as connection:
        research = (
            connection.execute(
                select(
                    _RELEASE.c.universe_definition_id,
                    _RELEASE.c.membership_revision_id,
                    _MEMBERSHIP_REVISION.c.coverage_end.label("membership_coverage_end"),
                    _MEMBERSHIP_REVISION.c.knowledge_cutoff_at.label(
                        "membership_knowledge_cutoff_at"
                    ),
                    _UNIVERSE.c.membership_mode,
                )
                .select_from(
                    _HEAD.join(
                        _RELEASE,
                        _RELEASE.c.asset_pool_revision_id == _HEAD.c.asset_pool_revision_id,
                    )
                    .join(
                        _MEMBERSHIP_REVISION,
                        _MEMBERSHIP_REVISION.c.membership_revision_id
                        == _RELEASE.c.membership_revision_id,
                    )
                    .join(
                        _UNIVERSE,
                        _UNIVERSE.c.universe_definition_id == _RELEASE.c.universe_definition_id,
                    )
                )
                .where(
                    and_(
                        _HEAD.c.usage_profile == "research_backtest",
                        _HEAD.c.activation_channel == lane.research_source_channel,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        if research is None:
            raise LookupError(f"research source head is absent: {lane.research_source_channel}")
        production = (
            connection.execute(
                select(
                    _HEAD.c.generation,
                    _RELEASE.c.membership_revision_id,
                    _RELEASE.c.universe_definition_id,
                    _RELEASE.c.coverage_start,
                    _RELEASE.c.coverage_end,
                )
                .select_from(
                    _HEAD.join(
                        _RELEASE,
                        _RELEASE.c.asset_pool_revision_id == _HEAD.c.asset_pool_revision_id,
                    )
                )
                .where(
                    and_(
                        _HEAD.c.usage_profile == "production_current",
                        _HEAD.c.activation_channel == lane.activation_channel,
                    )
                )
            )
            .mappings()
            .one_or_none()
        )
        source_profile = "production_current" if production is not None else "research_backtest"
        source_channel = (
            lane.activation_channel if production is not None else lane.research_source_channel
        )
        binding_rows = connection.execute(
            select(
                _BINDING.c.dataset_role,
                _BINDING.c.dataset_revision_id,
                _BINDING.c.quality_assessment_id,
                _REVISION.c.revision_fingerprint,
                _REVISION.c.coverage_start,
                _REVISION.c.coverage_end,
            )
            .select_from(
                _HEAD.join(
                    _RELEASE,
                    _RELEASE.c.asset_pool_revision_id == _HEAD.c.asset_pool_revision_id,
                )
                .join(
                    _BINDING,
                    _BINDING.c.data_binding_set_id == _RELEASE.c.data_binding_set_id,
                )
                .join(
                    _REVISION,
                    _REVISION.c.dataset_revision_id == _BINDING.c.dataset_revision_id,
                )
            )
            .where(
                and_(
                    _HEAD.c.usage_profile == source_profile,
                    _HEAD.c.activation_channel == source_channel,
                )
            )
        ).mappings()
        bindings = {str(item["dataset_role"]): dict(item) for item in binding_rows}
        shared_research_rows = connection.execute(
            select(
                _BINDING.c.dataset_role,
                _BINDING.c.dataset_revision_id,
                _BINDING.c.quality_assessment_id,
                _REVISION.c.revision_fingerprint,
                _REVISION.c.coverage_start,
                _REVISION.c.coverage_end,
            )
            .select_from(
                _HEAD.join(
                    _RELEASE,
                    _RELEASE.c.asset_pool_revision_id == _HEAD.c.asset_pool_revision_id,
                )
                .join(
                    _BINDING,
                    _BINDING.c.data_binding_set_id == _RELEASE.c.data_binding_set_id,
                )
                .join(
                    _REVISION,
                    _REVISION.c.dataset_revision_id == _BINDING.c.dataset_revision_id,
                )
            )
            .where(
                and_(
                    or_(
                        and_(
                            _HEAD.c.usage_profile == "research_backtest",
                            _HEAD.c.activation_channel == lane.research_source_channel,
                        ),
                        and_(
                            _HEAD.c.usage_profile == "production_current",
                            _HEAD.c.activation_channel == "production_us_etf_exact20",
                        ),
                    ),
                    _BINDING.c.dataset_role.in_(("treasury_3mo",)),
                )
            )
        ).mappings()
    context = dict(research)
    context["shared_research_bindings"] = {
        str(item["dataset_role"]): dict(item)
        for item in sorted(shared_research_rows, key=lambda item: item["coverage_end"])
    }
    if production is not None:
        current_rate = bindings.get("treasury_3mo")
        research_rate = context["shared_research_bindings"].get("treasury_3mo")
        if current_rate and (
            not research_rate or current_rate["coverage_end"] > research_rate["coverage_end"]
        ):
            context["shared_research_bindings"]["treasury_3mo"] = current_rate
        context.update(
            {
                "production_head_generation": int(production["generation"]),
                "production_coverage_end": production["coverage_end"],
                "production_coverage_start": production["coverage_start"],
                "membership_revision_id": production["membership_revision_id"],
                "universe_definition_id": production["universe_definition_id"],
                "parent_market_revision_id": bindings["valuation_market"]["dataset_revision_id"],
                "parent_market_fingerprint": bindings["valuation_market"]["revision_fingerprint"],
            }
        )
    context["calendar_parent_revision_id"] = bindings["calendar"]["dataset_revision_id"]
    context["calendar_parent_fingerprint"] = bindings["calendar"]["revision_fingerprint"]
    context["benchmark_market_revision_id"] = bindings["benchmark_market"]["dataset_revision_id"]
    context["benchmark_quality_assessment_id"] = bindings["benchmark_market"][
        "quality_assessment_id"
    ]
    context["benchmark_coverage_end"] = (
        production["coverage_end"]
        if production is not None
        else research["membership_coverage_end"]
    )
    benchmark_lane = {
        "us_stock_sp500": "us_etf_exact20",
        "cn_etf_industry6": "cn_etf_style9_plus_star1",
    }.get(lane_key)
    if benchmark_lane is not None:
        with engine.connect() as connection:
            benchmark = (
                connection.execute(
                    select(
                        _BINDING.c.dataset_revision_id,
                        _BINDING.c.quality_assessment_id,
                        _RELEASE.c.coverage_start,
                        _RELEASE.c.coverage_end,
                    )
                    .select_from(
                        _HEAD.join(
                            _RELEASE,
                            _RELEASE.c.asset_pool_revision_id == _HEAD.c.asset_pool_revision_id,
                        ).join(
                            _BINDING,
                            _BINDING.c.data_binding_set_id == _RELEASE.c.data_binding_set_id,
                        )
                    )
                    .where(
                        and_(
                            _HEAD.c.usage_profile == "production_current",
                            _HEAD.c.activation_channel
                            == PRODUCTION_LANES[benchmark_lane].activation_channel,
                            _BINDING.c.dataset_role == "benchmark_market",
                        )
                    )
                )
                .mappings()
                .one_or_none()
            )
        if benchmark is not None:
            context.update(
                {
                    "benchmark_market_revision_id": benchmark["dataset_revision_id"],
                    "benchmark_quality_assessment_id": benchmark["quality_assessment_id"],
                    "benchmark_coverage_end": benchmark["coverage_end"],
                }
            )
    rate = context["shared_research_bindings"].get("treasury_3mo")
    if rate is not None:
        from style_rotation.data.rate_publication import canonical_rate_quality

        context["shared_research_bindings"]["treasury_3mo"] = {
            **rate,
            "quality_assessment_id": canonical_rate_quality(engine, rate["dataset_revision_id"]),
        }
    return context


def _preflight_context(
    context: dict[str, Any],
    *,
    lane_key: ProductionLane,
    target_session: date,
) -> list[str]:
    blockers: list[str] = []
    if (
        context["membership_mode"] != "fixed_research_selection"
        and not context.get("independent_asset_acquisition", False)
        and (target_session - context["membership_coverage_end"]).days
        > CURRENT_MEMBERSHIP_MAX_AGE_CALENDAR_DAYS
    ):
        blockers.append("current_membership_evidence_stale")
    if lane_key == "us_stock_sp500" and (
        context.get("benchmark_coverage_end") is None
        or context["benchmark_coverage_end"] < target_session
    ):
        blockers.append("current_spy_benchmark_not_available")
    if lane_key in {"us_stock_sp500", "us_etf_exact20"} and (
        "treasury_3mo" not in context["shared_research_bindings"]
    ):
        blockers.append("shared_treasury_3mo_binding_not_available")
    if lane_key == "cn_etf_industry6" and (
        context.get("benchmark_coverage_end") is None
        or context["benchmark_coverage_end"] < target_session
    ):
        blockers.append("current_cn_510300_benchmark_not_available")
    return blockers


def _target_calendar(
    now: datetime,
    explicit_target: date | None,
    *,
    market_key: str,
    history_start: date | None = None,
) -> tuple[date, Any]:
    generator = XSHGCalendarGenerator() if market_key == "CN" else XNYSCalendarGenerator()
    calendar_start = now.date() - timedelta(days=2700)
    if history_start is not None:
        calendar_start = min(calendar_start, history_start - timedelta(days=60))
    generated = generator.generate(calendar_start, now.date())
    policy = load_daily_refresh_policy("CN" if market_key == "CN" else "US")
    safe_target = latest_safe_completed_session(
        session_closes=tuple((item.session_date, item.close_at_utc) for item in generated.sessions),
        now=now,
        safe_delay_minutes=policy.safe_delay_after_close_minutes,
    )
    if explicit_target is not None and explicit_target > safe_target:
        raise ValueError("requested production target is not safely complete")
    target = explicit_target or safe_target
    if target not in {item.session_date for item in generated.sessions}:
        raise ValueError("requested production target is not in the bound market calendar")
    return target, generated


def _provider(market_key: str) -> Any:
    if market_key == "CN":
        return AkshareSinaDailySeriesProvider()
    return YahooDailySeriesProvider(DirectYahooChartAdapter())


def _subjects(
    engine: Any,
    *,
    context: dict[str, Any],
    lane_key: ProductionLane,
    target_session: date,
) -> tuple[ProductionRefreshSubject, ...]:
    lane = PRODUCTION_LANES[lane_key]
    provider_key = "akshare_sina" if lane.market_key == "CN" else "yahoo_yfinance"
    identifier_type = (
        "acquisition_symbol_current"
        if context["membership_mode"] == "current_snapshot"
        else "acquisition_symbol_hint"
    )
    identifier_session = (
        context.get("listing_observed_session", context["membership_coverage_end"])
        if context["membership_mode"] == "current_snapshot"
        else target_session
    )
    with engine.connect() as connection:
        rows = (
            connection.execute(
                select(
                    _SECURITY.c.security_sid,
                    _SECURITY.c.instrument_family,
                    _LISTING.c.listing_sid,
                    _LISTING.c.market_key,
                    _LISTING.c.venue_mic,
                    _LISTING.c.currency,
                    _LISTING.c.calendar_key,
                    _LISTING.c.valid_from,
                    _LISTING.c.valid_to,
                    _IDENTIFIER.c.identifier_value.label("provider_symbol"),
                )
                .select_from(
                    _MEMBERSHIP.join(
                        _SECURITY,
                        _SECURITY.c.security_sid == _MEMBERSHIP.c.security_sid,
                    )
                    .join(
                        _LISTING,
                        _LISTING.c.security_sid == _SECURITY.c.security_sid,
                    )
                    .join(
                        _IDENTIFIER,
                        and_(
                            _IDENTIFIER.c.security_sid == _SECURITY.c.security_sid,
                            _IDENTIFIER.c.listing_sid == _LISTING.c.listing_sid,
                            _IDENTIFIER.c.provider_key == provider_key,
                            _IDENTIFIER.c.identifier_type == identifier_type,
                        ),
                    )
                )
                .where(
                    and_(
                        _MEMBERSHIP.c.membership_revision_id == context["membership_revision_id"],
                        _MEMBERSHIP.c.effective_from <= target_session,
                        (_MEMBERSHIP.c.effective_to.is_(None))
                        | (_MEMBERSHIP.c.effective_to > target_session),
                        (_LISTING.c.valid_from.is_(None))
                        | (_LISTING.c.valid_from <= target_session),
                        (_LISTING.c.valid_to.is_(None)) | (_LISTING.c.valid_to > target_session),
                        (_IDENTIFIER.c.valid_from.is_(None))
                        | (_IDENTIFIER.c.valid_from <= identifier_session),
                        (_IDENTIFIER.c.valid_to.is_(None))
                        | (_IDENTIFIER.c.valid_to > identifier_session),
                    )
                )
            )
            .mappings()
            .all()
        )
    if not rows:
        raise ValueError("production membership has no current Listing subjects")
    with engine.connect() as connection:
        transitions = list(
            connection.execute(
                text(
                    "SELECT from_listing_sid,to_listing_sid,effective_from FROM "
                    "catalog.listing_transition "
                    "WHERE known_at<=now() ORDER BY effective_from"
                )
            ).mappings()
        )
    starts = {r["to_listing_sid"]: r["effective_from"] for r in transitions}
    stops = {r["from_listing_sid"]: r["effective_from"] for r in transitions}
    by_security: dict[uuid.UUID, dict[str, Any]] = {}
    for row in rows:
        row = dict(row)
        row["valid_from"] = starts.get(row["listing_sid"], row["valid_from"])
        row["valid_to"] = stops.get(row["listing_sid"], row["valid_to"])
        if (row["valid_from"] is not None and target_session < row["valid_from"]) or (
            row["valid_to"] is not None and target_session >= row["valid_to"]
        ):
            continue
        if (
            str(row["market_key"]) != lane.market_key
            or str(row["instrument_family"]) != lane.instrument_family
        ):
            raise ValueError("production membership crosses its market/instrument lane")
        security_sid = row["security_sid"]
        if security_sid in by_security:
            raise ValueError("production Security resolves to multiple current Listings")
        by_security[security_sid] = dict(row)
    return tuple(
        ProductionRefreshSubject(
            security_sid=item["security_sid"],
            listing_sid=item["listing_sid"],
            provider_symbol=str(item["provider_symbol"]).upper(),
            provider_key=provider_key,
            market_key=str(item["market_key"]),
            venue_mic=str(item["venue_mic"]),
            currency=str(item["currency"]),
            calendar_key=str(item["calendar_key"]),
            listing_valid_from=item["valid_from"] or date(1900, 1, 1),
            listing_valid_to=item["valid_to"],
        )
        for item in sorted(by_security.values(), key=lambda row: str(row["security_sid"]))
    )


def _publish_calendar(
    repository: V024BaselineRepository,
    *,
    context: dict[str, Any],
    generated: Any,
    target_session: date,
    asset_history_retention_sessions: int,
    output_root: Path,
    data_root: Path | None = None,
) -> tuple[DatasetRevisionManifest, uuid.UUID, DatasetAssessment]:
    sessions = [item for item in generated.sessions if item.session_date <= target_session]
    sessions = sessions[-asset_history_retention_sessions:]
    calendar_keys = (
        ("XSHG", "XSHE") if generated.calendar_key == "XSHG" else (generated.calendar_key,)
    )
    frame = pd.concat(
        [
            pd.DataFrame([asdict(item) for item in sessions]).assign(calendar_key=calendar_key)
            for calendar_key in calendar_keys
        ],
        ignore_index=True,
    )
    frame = frame.set_index(["calendar_key", "session_date"])
    generation_fingerprint = sha256_hexdigest(
        {
            "library": generated.library_name,
            "library_version": generated.library_version,
            "sessions": [item.session_date for item in sessions],
            "closes": [item.close_at_utc for item in sessions],
        }
    )
    manifest = publish_dataset_revision(
        object_root=output_root / "objects",
        manifest_root=output_root / "manifests",
        dataset_key="calendar_session",
        domain="calendar_session",
        subject_identity="calendar_key",
        time_axis="session_date",
        frame=frame,
        generation_fingerprint=generation_fingerprint,
        schema_fingerprint=sha256_hexdigest(
            {
                "fields": ["calendar_key", "session_date", "open_at_utc", "close_at_utc"],
                "calendars": calendar_keys,
            }
        ),
        cleaning_version_fingerprint=sha256_hexdigest(
            {"library": generated.library_name, "version": generated.library_version}
        ),
        source_identity_by_subject={
            key: (context["calendar_parent_fingerprint"],) for key in calendar_keys
        },
    )
    revision_id = repository.publish_dataset_revision(
        manifest,
        knowledge_cutoff_at=datetime.now(UTC),
        inputs=(
            RevisionInput(
                input_kind="dataset_revision",
                input_id=context["calendar_parent_revision_id"],
                input_fingerprint=context["calendar_parent_fingerprint"],
                role="calendar_parent_revision",
                ordinal=0,
            ),
        ),
    )
    from style_rotation.data.ingestion.research import register_location

    register_location(
        repository._engine,
        data_root or output_root.parent.parent.parent,
        revision_id,
        manifest.revision_fingerprint,
        output_root / "manifests" / (manifest.revision_fingerprint + ".json"),
    )
    blockers = int(
        frame.reset_index().duplicated(["calendar_key", "session_date"]).any()
        or (frame["close_at_utc"] <= frame["open_at_utc"]).any()
        or sessions[-1].session_date != target_session
        or set(frame.reset_index()["calendar_key"]) != set(calendar_keys)
    )
    policy_fingerprint = sha256_hexdigest(
        {"policy": "calendar_session_production_v0.24", "target": target_session}
    )
    assessment = DatasetAssessment(
        quality_assessment_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:calendar-production-assessment:"
            f"{manifest.revision_fingerprint}:{policy_fingerprint}",
        ),
        dataset_revision_id=revision_id,
        usage_profile="production_current",
        policy_key="calendar_session_production_v0.24",
        policy_fingerprint=policy_fingerprint,
        admission_status="blocked" if blockers else "passed",
        blocker_count=blockers,
        finding_document={"calendar_integrity_blocked": bool(blockers)},
        disclosure_document={
            "library": generated.library_name,
            "library_version": generated.library_version,
            "latest_completed_session": target_session.isoformat(),
        },
        assessed_at=datetime.now(UTC),
    )
    repository.record_dataset_assessment(assessment)
    if blockers:
        raise ValueError("production calendar quality gate blocked")
    return manifest, revision_id, assessment


def _load_parent_market(
    *, context: dict[str, Any], output_root: Path
) -> tuple[DatasetRevisionManifest | None, pd.DataFrame | None]:
    fingerprint = context.get("parent_market_fingerprint")
    if fingerprint is None:
        return None, None
    manifest = load_dataset_revision_manifest(output_root / "manifests" / f"{fingerprint}.json")
    return manifest, resolve_dataset_revision(
        object_root=output_root / "objects",
        manifest=manifest,
    ).set_index(["listing_sid", "session_date"])


def _acquire_and_clean(
    plan: ProductionRefreshPlan,
    *,
    engine: Any,
    provider: Any,
    operations: V024ProductionRefreshRepository,
    run: Any,
    raw_root: Path,
    parent_frame: pd.DataFrame | None,
    max_workers: int,
    snapshot_factory=None,
    normalized_observer=None,
) -> tuple[pd.DataFrame, list[dict[str, Any]], dict[str, Any]]:
    snapshots = (snapshot_factory or DailyRawSnapshotService)(engine, object_root=raw_root)
    policy = load_daily_refresh_policy(plan.market_key)
    from style_rotation.data.security_distribution import read_distributions
    distribution_map = read_distributions(
        engine, [s.security_sid for s in plan.subjects], known_at=datetime.now(UTC))
    requests: dict[
        Any, tuple[ProductionRefreshSubject, uuid.UUID, date, ProviderFetchRequest, Any]
    ] = {}
    network_request_count = 0
    reused_raw_snapshot_count = 0
    parent_groups = (
        {str(sid): group for sid, group in parent_frame.groupby(level="listing_sid", sort=False)}
        if parent_frame is not None
        else {}
    )
    starts = incremental_starts(plan, parent_groups, policy.daily_market_overlap_sessions)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for subject in plan.subjects:
            start = starts[str(subject.listing_sid)]
            attempt_id = operations.start_subject(
                run,
                subject_key=str(subject.listing_sid),
                provider_key=subject.provider_key,
            )
            request = provider_request(
                _slice(
                    subject,
                    start=start,
                    end_exclusive=plan.acquisition_end_exclusive,
                    mode="cold_start" if start == plan.acquisition_start else "incremental",
                )
            )
            cached = snapshots.reuse_exact(
                provider_key=provider.provider_key,
                request=request,
            )
            if cached is None:
                future = executor.submit(provider.fetch, request)
                cached_publication = None
                network_request_count += 1
            else:
                cached_publication, cached_response = cached
                future = executor.submit(_identity_provider_response, cached_response)
                reused_raw_snapshot_count += 1
            requests[future] = (
                subject,
                attempt_id,
                start,
                request,
                cached_publication,
            )
        updates: list[pd.DataFrame] = []
        snapshot_rows: list[dict[str, Any]] = []
        failures: list[dict[str, str]] = []
        cleaning_findings: list[dict[str, Any]] = []
        full_rebase_count = 0
        for future in as_completed(requests):
            subject, attempt_id, start, request, cached_publication = requests[future]
            active_attempt_id: uuid.UUID | None = attempt_id
            try:
                response = future.result()
                publication = cached_publication or snapshots.publish(
                    run_id=run.run_id,
                    provider_key=provider.provider_key,
                    request=request,
                    response=response,
                    scope_artifact_id=run.plan_artifact_id,
                )
                update_frame = _clean_provider_payload(
                    subject,
                    response,
                    plan=plan,
                    distributions=distribution_map.get(subject.security_sid, ()),
                )
                if normalized_observer is not None:
                    normalized_observer(subject, response, publication, update_frame)
                operations.finish_subject(
                    run,
                    attempt_id=attempt_id,
                    status="completed",
                    source_snapshot_id=publication.snapshot_id,
                )
                active_attempt_id = None
                snapshot_rows.append(
                    {
                        "snapshot_id": publication.snapshot_id,
                        "payload_hash": publication.payload_hash,
                        "security_sid": subject.security_sid,
                        "listing_sid": subject.listing_sid,
                        "provider_symbol": subject.provider_symbol,
                        "fetched_at": response.fetched_at,
                        "request_start": start,
                    }
                )
                if (
                    start > plan.acquisition_start
                    and parent_frame is not None
                    and _overlap_changed(parent_groups[str(subject.listing_sid)], update_frame)
                ):
                    full_rebase_count += 1
                    rebase_attempt = operations.start_subject(
                        run,
                        subject_key=str(subject.listing_sid),
                        provider_key=subject.provider_key,
                        attempt_number=2,
                    )
                    active_attempt_id = rebase_attempt
                    full_request = provider_request(
                        _slice(
                            subject,
                            start=plan.acquisition_start,
                            end_exclusive=plan.acquisition_end_exclusive,
                            mode="cold_start",
                        )
                    )
                    full_cached = snapshots.reuse_exact(
                        provider_key=provider.provider_key, request=full_request
                    )
                    if full_cached is None:
                        network_request_count += 1
                        full_response = provider.fetch(full_request)
                        full_publication = snapshots.publish(
                            run_id=run.run_id,
                            provider_key=provider.provider_key,
                            request=full_request,
                            response=full_response,
                            scope_artifact_id=run.plan_artifact_id,
                        )
                    else:
                        full_publication, full_response = full_cached
                        reused_raw_snapshot_count += 1
                    update_frame = _clean_provider_payload(
                        subject,
                        full_response,
                        plan=plan,
                        distributions=distribution_map.get(subject.security_sid, ()),
                    )
                    if normalized_observer is not None:
                        normalized_observer(subject, full_response, full_publication, update_frame)
                    operations.finish_subject(
                        run,
                        attempt_id=rebase_attempt,
                        status="completed",
                        source_snapshot_id=full_publication.snapshot_id,
                    )
                    active_attempt_id = None
                    snapshot_rows.append(
                        {
                            "snapshot_id": full_publication.snapshot_id,
                            "payload_hash": full_publication.payload_hash,
                            "security_sid": subject.security_sid,
                            "listing_sid": subject.listing_sid,
                            "provider_symbol": subject.provider_symbol,
                            "fetched_at": full_response.fetched_at,
                            "request_start": plan.acquisition_start,
                        }
                    )
                cleaning_findings.extend(
                    dict(item) for item in update_frame.attrs.get("cleaning_findings", ())
                )
                updates.append(update_frame)
            except Exception as error:
                if active_attempt_id is not None:
                    operations.finish_subject(
                        run,
                        attempt_id=active_attempt_id,
                        status="failed",
                        failure_code="provider_or_cleaning_failed",
                        failure_document={
                            "error_type": type(error).__name__,
                            "message": str(error),
                        },
                    )
                failures.append(
                    {
                        "listing_sid": str(subject.listing_sid),
                        "provider_symbol": subject.provider_symbol,
                        "message": str(error),
                    }
                )
    if failures:
        raise ValueError(f"partial provider refresh blocked: {failures[:10]}")
    merged = merge_canonical_increment(parent_frame, tuple(updates))
    required = set(plan.calculation_sessions)
    subjects = {str(item.listing_sid) for item in plan.subjects}
    session_values = pd.to_datetime(merged.index.get_level_values("session_date")).date
    selector = merged.index.get_level_values("listing_sid").astype(str).isin(subjects) & pd.Index(
        session_values
    ).isin(required)
    canonical = _rebase_publication_window(merged.loc[selector].sort_index())
    incremental_count = sum(
        item["request_start"] > plan.acquisition_start for item in snapshot_rows
    )
    warning_reason_counts: dict[str, int] = {}
    for finding in cleaning_findings:
        reason = str(finding.get("rule_code", "unspecified_cleaning_warning"))
        warning_reason_counts[reason] = warning_reason_counts.get(reason, 0) + 1
    return (
        canonical,
        snapshot_rows,
        {
            "mode": "incremental_with_overlap" if incremental_count else "cold_start",
            "request_count": len(snapshot_rows),
            "network_request_count": network_request_count,
            "reused_raw_snapshot_count": reused_raw_snapshot_count,
            "cleaning_payload_cache": dict(hits=_CLEANED_PAYLOADS.hits,
                misses=_CLEANED_PAYLOADS.misses, evictions=_CLEANED_PAYLOADS.evictions,
                retained_bytes=_CLEANED_PAYLOADS.bytes),
            "incremental_request_count": incremental_count,
            "cold_start_request_count": len(snapshot_rows) - incremental_count,
            "full_rebase_request_count": full_rebase_count,
            "overlap_sessions": policy.daily_market_overlap_sessions,
            "incremental_maintenance": merged.attrs.get("incremental_maintenance", {}),
            "cleaning_warning_count": len(cleaning_findings),
            "cleaning_warning_reason_counts": dict(sorted(warning_reason_counts.items())),
            "cleaning_warning_symbols": sorted(
                {str(item["symbol"]) for item in cleaning_findings if item.get("symbol")}
            ),
        },
    )


def _rebase_publication_window(frame: pd.DataFrame) -> pd.DataFrame:
    # The first return has no prior close. Preserve the event fact nonetheless;
    # the canonical calculator treats the first row as the coordinate anchor.
    adjusted = ("total_return_index", "adjustment_factor", "open_adj", "high_adj",
                "low_adj", "close_adj")
    if not set(adjusted).issubset(frame.columns):
        return build_total_return_panel(frame.copy())
    result = frame.copy()
    anchors = result.groupby(level="listing_sid")["total_return_index"].transform("first")
    if not np.isfinite(anchors).all() or (anchors <= 0).any():
        raise ValueError("publication_window_invalid_return_anchor")
    result.loc[:, list(adjusted)] = result.loc[:, list(adjusted)].div(anchors, axis=0)
    first = ~result.index.get_level_values("listing_sid").duplicated()
    result.loc[first, "period_return"] = np.nan
    return result


from style_rotation.runtime.reuse_cache import ByteReuseCache

_CLEANED_PAYLOADS = ByteReuseCache(64 * 1024**2, maximum_entries=64)


def _clean_provider_payload(subject, response, *, plan, distributions=()):
    import hashlib
    key = sha256_hexdigest(dict(
        payload=hashlib.sha256(response.payload).hexdigest(), subject=subject.model_dump(mode="json"),
        cleaning=plan.cleaning_fingerprint, end=plan.acquisition_end_exclusive,
        start=plan.asset_history_sessions[0], distributions=distributions,
    ))
    frame, reused = _CLEANED_PAYLOADS.get_or_compute(key, lambda: _clean_provider_payload_uncached(
        subject, response, plan=plan, distributions=distributions))
    # Byte-identical observations share parsed facts, while observation provenance
    # remains attached to this capture. Values never escape by mutable alias.
    frame["source_as_of_at"] = response.as_of_at
    frame.attrs["cleaning_cache_reused"] = reused
    return frame


def _clean_provider_payload_uncached(
    subject: ProductionRefreshSubject,
    response: ProviderRawResponse,
    *,
    plan: ProductionRefreshPlan,
    distributions=(),
) -> pd.DataFrame:
    if subject.provider_key == "akshare_sina":
        return clean_akshare_sina_payload(
            response.payload,
            symbol=subject.provider_symbol,
            listing_sid=str(subject.listing_sid),
            security_sid=str(subject.security_sid),
            as_of_at=response.as_of_at,
            end_exclusive=plan.acquisition_end_exclusive,
        )
    return clean_yahoo_chart_payload(
        response.payload,
        symbol=subject.provider_symbol,
        listing_sid=str(subject.listing_sid),
        security_sid=str(subject.security_sid),
        as_of_at=response.as_of_at,
        exclude_incomplete_observations=True,
        exclude_invalid_observations=True,
        coordinate_required_start=plan.asset_history_sessions[0],
        listing_start=subject.listing_valid_from,
        distributions=distributions,
    )


def _slice(
    subject: ProductionRefreshSubject,
    *,
    start: date,
    end_exclusive: date,
    mode: Literal["incremental", "cold_start"],
) -> Any:
    from style_rotation.data.refresh.planning import AcquisitionSlice

    return AcquisitionSlice(
        subject_key=str(subject.listing_sid),
        provider_key=subject.provider_key,
        provider_symbol=subject.provider_symbol,
        start=start,
        end_exclusive=end_exclusive,
        mode=mode,
    )


def _identity_provider_response(response: ProviderRawResponse) -> ProviderRawResponse:
    return response


def incremental_starts(plan, parent_groups, overlap_sessions):
    """One grouped parent index; include internal gaps and a bounded correction overlap."""
    from bisect import bisect_left, bisect_right

    sessions = tuple(plan.asset_history_sessions)
    result = {}
    for subject in plan.subjects:
        key = str(subject.listing_sid)
        frame = parent_groups.get(key)
        if frame is None or frame.empty:
            result[key] = plan.acquisition_start
            continue
        days = tuple(pd.DatetimeIndex(frame.index.get_level_values("session_date")).date)
        first, last = min(days), max(days)
        floor = max(plan.acquisition_start, subject.listing_valid_from)
        if first > floor:
            result[key] = plan.acquisition_start
            continue
        stop = bisect_right(sessions, last)
        if not stop:
            result[key] = plan.acquisition_start
            continue
        start = sessions[max(0, stop - overlap_sessions)]
        observed = set(days)
        gap = next(
            (
                day
                for day in sessions[bisect_left(sessions, max(first, floor)) : stop]
                if day not in observed
            ),
            None,
        )
        result[key] = min(start, gap) if gap is not None else start
    return result


def _incremental_start(
    plan: ProductionRefreshPlan,
    *,
    subject: ProductionRefreshSubject,
    parent_frame: pd.DataFrame | None,
    overlap_sessions: int,
) -> date:
    if parent_frame is None:
        return plan.acquisition_start
    listing = parent_frame.loc[
        parent_frame.index.get_level_values("listing_sid").astype(str) == str(subject.listing_sid)
    ]
    if listing.empty:
        return plan.acquisition_start
    first = pd.Timestamp(listing.index.get_level_values("session_date").min()).date()
    if first > max(plan.acquisition_start, subject.listing_valid_from):
        return plan.acquisition_start
    watermark = pd.Timestamp(listing.index.get_level_values("session_date").max()).date()
    sessions = list(plan.asset_history_sessions)
    before = [ordinal for ordinal, session in enumerate(sessions) if session <= watermark]
    if not before:
        return plan.acquisition_start
    return sessions[max(0, before[-1] - overlap_sessions + 1)]


def _overlap_changed(parent: pd.DataFrame, update: pd.DataFrame) -> bool:
    fields = [
        "open_provider_split_normalized",
        "high_provider_split_normalized",
        "low_provider_split_normalized",
        "close_provider_split_normalized",
        "volume_provider_split_normalized",
        "cash_dividend",
        "capital_gain_distribution",
        "split_ratio",
    ]
    overlap = parent.index.intersection(update.index)
    if overlap.empty:
        return True
    left = parent.loc[overlap, fields].apply(pd.to_numeric, errors="coerce")
    right = update.loc[overlap, fields].apply(pd.to_numeric, errors="coerce")
    from style_rotation.data.market_numeric import numeric_equal

    # A bounded volume correction does not change the price/action coordinate.
    # Keep its new rows for publication, without downloading years of prices.
    # Use the same representation tolerance as admission; invalids still fail.
    return any(
        not numeric_equal(field, left[field], right[field])
        for field in fields
        if field != "volume_provider_split_normalized"
    )


def _source_fingerprints(
    plan: ProductionRefreshPlan,
    *,
    snapshot_rows: list[dict[str, Any]],
    parent_manifest: DatasetRevisionManifest | None,
) -> dict[str, tuple[str, ...]]:
    sources: dict[str, set[str]] = {str(item.listing_sid): set() for item in plan.subjects}
    if parent_manifest is not None:
        for partition in parent_manifest.partitions:
            for subject, fingerprints in partition.source_fingerprints_by_subject.items():
                if subject in sources:
                    sources[subject].update(fingerprints)
    for item in snapshot_rows:
        sources[str(item["listing_sid"])].add(str(item["payload_hash"]))
    return {key: tuple(sorted(value)) for key, value in sources.items()}


def _market_assessment(
    revision_id: uuid.UUID,
    *,
    quality_report: Any,
    plan: ProductionRefreshPlan,
    assessed_at: datetime,
) -> DatasetAssessment:
    policy_document = {
        "policy": "daily_ohlcv_production_current_v0.24",
        "plan": plan.fingerprint,
        "asset_history_retention": len(plan.asset_history_sessions),
    }
    reviewed = tuple(
        asdict(f)
        for f in quality_report.findings
        if f.reason_code == "reviewed_historical_price_gap"
    )
    if reviewed:
        policy_document["policy"] = "daily_ohlcv_reviewed_history_gaps_v030"
        policy_document["reviewed_history_gaps"] = reviewed
    policy_fingerprint = sha256_hexdigest(policy_document)
    return DatasetAssessment(
        quality_assessment_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:production-market-assessment:"
            f"{quality_report.revision_fingerprint}:{policy_fingerprint}",
        ),
        dataset_revision_id=revision_id,
        usage_profile="production_current",
        policy_key=policy_document["policy"],
        policy_fingerprint=policy_fingerprint,
        admission_status=quality_report.status,
        blocker_count=quality_report.blocker_count,
        finding_document={
            "findings": _json_document([asdict(item) for item in quality_report.findings]),
            "common": _json_document(asdict(quality_report.common_revision_quality)),
        },
        disclosure_document={
            "target_session": plan.target_session.isoformat(),
            "asset_history_retention_sessions": len(plan.asset_history_sessions),
            "population_count": len(plan.subjects),
        },
        assessed_at=assessed_at,
    )


def _refresh_shared_rate_if_stale(
    binding: dict[str, Any],
    *,
    target_session: date,
    database_url: str,
    object_root: Path,
    contract_path: Path,
) -> dict[str, Any]:
    """Refresh real rate observations without rebinding historical research inputs."""
    if (target_session - binding["coverage_end"]).days <= 5:
        return binding
    command = [
        sys.executable,
        str(Path(__file__).with_name("publish_v024_dgs3mo_research_baseline.py")),
        "--database-url",
        database_url,
        "--contract",
        str(contract_path),
        "--output-root",
        str(object_root / "shared" / "reference-rate"),
        "--data-root",
        str(object_root.parent),
        "--end",
        target_session.isoformat(),
        "--dataset-only",
    ]
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
    if completed.returncode:
        logging.getLogger(__name__).error(
            "Reference rate refresh failed: %s",
            getattr(completed, "stderr", "").replace(database_url, "[database]")[-3000:],
        )
        raise ValueError("production_reference_rate_refresh_failed")
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    if payload.get("status") != "published":
        raise ValueError("production_reference_rate_refresh_not_published")
    return {
        **binding,
        "dataset_revision_id": uuid.UUID(payload["dataset_revision_id"]),
        "quality_assessment_id": uuid.UUID(payload["quality_assessment_id"]),
        "revision_fingerprint": payload["revision_fingerprint"],
        "coverage_start": date.fromisoformat(payload["coverage_start"]),
        "coverage_end": date.fromisoformat(payload["coverage_end"]),
    }


def _assess_shared_production_rate(
    repository: V024BaselineRepository,
    binding: dict[str, Any],
    *,
    target_session: date,
    assessed_at: datetime,
) -> uuid.UUID:
    """Assess one shared immutable rate revision for production use without copying it."""

    coverage_end = binding["coverage_end"]
    if not isinstance(coverage_end, date):
        raise ValueError("shared production rate coverage is invalid")
    staleness_days = (target_session - coverage_end).days
    policy_document = {
        "policy": "dgs3mo_production_available_rate_v1",
        "series_key": "dgs3mo_daily",
        "warning_after_calendar_days": 5,
        "block_after_calendar_days": 10,
        "target_session": target_session,
    }
    policy_fingerprint = sha256_hexdigest(policy_document)
    blocked = staleness_days > 10
    assessment = DatasetAssessment(
        quality_assessment_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            "MigratoryBird-v0.24:dataset-assessment:"
            f"{binding['dataset_revision_id']}:production_current:{policy_fingerprint}",
        ),
        dataset_revision_id=binding["dataset_revision_id"],
        usage_profile="production_current",
        policy_key="dgs3mo_production_available_rate_v1",
        policy_fingerprint=policy_fingerprint,
        admission_status="blocked" if blocked else "passed",
        blocker_count=int(blocked),
        finding_document={
            "source_research_quality_assessment_id": str(binding["quality_assessment_id"]),
            "coverage_end": coverage_end.isoformat(),
            "staleness_calendar_days": staleness_days,
            "warning": staleness_days > 5,
        },
        disclosure_document={
            "storage": "shared_immutable_dataset_revision",
            "profile_assessment": "production_current",
            "no_data_copy": True,
        },
        assessed_at=assessed_at,
    )
    repository.record_dataset_assessment(assessment)
    if blocked:
        raise ValueError("shared production DGS3MO revision is stale")
    return assessment.quality_assessment_id


def _eligibility_disclosure(eligibility: tuple[Any, ...]) -> dict[str, Any]:
    reasons: dict[str, int] = {}
    eligible = 0
    for item in eligibility:
        if item.freshness_state != "blocked":
            eligible += 1
        for reason in item.reason_codes:
            reasons[reason] = reasons.get(reason, 0) + 1
    return {
        "current_member_count": len(eligibility),
        "eligible_count": eligible,
        "explicitly_excluded_count": len(eligibility) - eligible,
        "exclusion_reason_counts": dict(sorted(reasons.items())),
    }


def _write_json(path: Path, document: dict[str, Any]) -> None:
    encoded = json.dumps(document, sort_keys=True, indent=2).encode("utf-8") + b"\n"
    if path.exists() and path.read_bytes() == encoded:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(encoded)


def _json_document(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("timestamp must include a timezone")
    return parsed


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Refresh one MigratoryBird v0.24 production lane")
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--lane", choices=tuple(PRODUCTION_LANES), required=True)
    parser.add_argument("--object-root", type=Path, default=Path("data/v024/production-current"))
    parser.add_argument("--target-session", type=date.fromisoformat)
    parser.add_argument(
        "--history-start",
        type=date.fromisoformat,
        help="Explicit immutable history origin required by a deployed product",
    )
    parser.add_argument("--now", type=_parse_datetime)
    parser.add_argument("--worker-key", default="v024-production-refresh-local")
    parser.add_argument("--max-workers", type=int, default=8)
    parser.add_argument(
        "--evidence-user-agent",
        default="MigratoryBird/0.24 public-evidence-refresh",
        help="Descriptive non-personal User-Agent for public evidence requests",
    )
    parser.add_argument("--dry-run", action="store_true")
    return parser


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PublicEvidenceUnavailableError:
        print(json.dumps({"status": "source_unavailable"}), flush=True)
        raise
