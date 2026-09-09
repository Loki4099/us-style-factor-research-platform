"""Build and activate the first v0.24 research-qualified Asset Pool.

The command consumes reviewed migration evidence, never legacy ``Adj Close``.
It builds the append-stable system total-return coordinate, freezes an XNYS
calendar, assesses both Dataset revisions, derives objective time-local asset
state from historical membership and usable observations, and atomically
activates one ``research_backtest`` head. Configuration-specific warm-up and
selection readiness belong to the experiment runtime.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from sqlalchemy import select, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.baseline import (
    DatasetAssessment,
    FixedMembershipRow,
    QualifiedImportManifest,
    ResearchAssetBinding,
    ResearchAssetStateRow,
    RevisionInput,
    V024BaselineRepository,
)
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.revision.contracts import (
    DatasetRevisionManifest,
    publish_dataset_revision,
    publish_market_daily_revision,
)
from style_rotation.data.revision.quality import assess_dataset_revision
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.persistence.v024_schema import V024_METADATA

_IMPORT = V024_METADATA.tables["data.qualified_import_snapshot"]
_HEAD = V024_METADATA.tables["data.asset_pool_head"]
_RELEASE = V024_METADATA.tables["data.asset_pool_release"]
_BINDING = V024_METADATA.tables["data.asset_pool_data_binding"]
_GATE = V024_METADATA.tables["data.quality_gate_assessment"]
_ASSET_STATE = V024_METADATA.tables["data.research_asset_state_interval"]
_MEMBERSHIP_INTERVAL = V024_METADATA.tables["data.universe_membership_interval"]
_SECURITY = V024_METADATA.tables["catalog.security"]
_LISTING = V024_METADATA.tables["catalog.listing"]

MARKET_FIELDS = (
    "security_sid",
    "currency",
    "open_provider_split_normalized",
    "high_provider_split_normalized",
    "low_provider_split_normalized",
    "close_provider_split_normalized",
    "volume_provider_split_normalized",
    "close_as_traded",
    "cash_dividend",
    "capital_gain_distribution",
    "split_ratio",
    "period_return",
    "total_return_index",
    "adjustment_factor",
    "open_adj",
    "high_adj",
    "low_adj",
    "close_adj",
    "source_as_of_at",
    "source_row_fingerprint",
)


def main() -> int:
    arguments = _parser().parse_args()
    qualified_path = arguments.qualified_import.resolve()
    root = qualified_path.parent
    qualified = QualifiedImportManifest.model_validate_json(
        qualified_path.read_text(encoding="utf-8")
    )
    export_path = root / qualified.object_uri
    _verify_file(export_path, qualified.content_hash, qualified.byte_count)
    export = json.loads(export_path.read_text(encoding="utf-8"))
    expected_universe_mode = (
        "reconstructed_membership"
        if arguments.research_profile == "sp500_historical"
        else "fixed_dataset_assets"
    )
    if export.get("universe_mode", "reconstructed_membership") != expected_universe_mode:
        raise ValueError(
            "Qualified-import universe mode does not match the selected research profile"
        )
    objects = {(item["role"], item["partition"]): item for item in export["objects"]}
    required_roles = {
        "identity_map",
        "market_daily_legacy_evidence",
        "corporate_action_evidence",
    }
    if arguments.research_profile == "sp500_historical":
        required_roles.add("membership_event_evidence")
    observed_roles = {role for role, _partition in objects}
    if not required_roles <= observed_roles:
        raise ValueError(
            "Qualified import is missing required research evidence: "
            f"{sorted(required_roles - observed_roles)}"
        )
    source_coverage_start = date.fromisoformat(export["source_summary"]["coverage_start"])
    asset_state_start = arguments.asset_state_start or source_coverage_start
    research_end = min(
        arguments.research_end,
        date.fromisoformat(export["source_summary"]["action_coverage_end"]),
    )
    if research_end < asset_state_start:
        raise ValueError("Action evidence ends before the research asset-state window")
    contract_document = json.loads(arguments.contract.read_text(encoding="utf-8"))
    DataContractsCatalog.model_validate(contract_document)
    contract_by_key = {item["key"]: item for item in contract_document["datasets"]}

    canonical_root = arguments.output_root.resolve()
    object_root = canonical_root / "objects"
    manifest_root = canonical_root / "manifests"
    market_schema_fingerprint = sha256_hexdigest(contract_by_key["market_daily_bar"])
    cleaning_fingerprint = sha256_hexdigest(
        {
            "contract": next(
                item for item in contract_document["cleaning"] if item["key"] == "adjusted_ohlc"
            ),
            "implementation_sha256": _file_hash(
                Path("src/style_rotation/data/total_return.py").resolve()
            ),
        }
    )
    market_generation_fingerprint = sha256_hexdigest(
        {
            "qualified_import": qualified.content_hash,
            "research_end": research_end,
            "cleaning_fingerprint": cleaning_fingerprint,
            "base_session_policy": "drop_leading_distribution_without_prior_close",
        }
    )
    bars, bar_hashes_by_listing = _load_market_evidence(root, objects, research_end)
    market_manifest = _find_matching_market_manifest(
        manifest_root,
        generation_fingerprint=market_generation_fingerprint,
        schema_fingerprint=market_schema_fingerprint,
        cleaning_fingerprint=cleaning_fingerprint,
    )
    if market_manifest is None:
        identities = _load_object(root, objects[("identity_map", "all")])
        actions = _load_object(root, objects[("corporate_action_evidence", "all")])
        canonical, reconciliation, base_rows_removed = _build_canonical(
            bars,
            identities,
            actions,
            source_as_of_at=qualified.extracted_at,
            action_object_hash=str(objects[("corporate_action_evidence", "all")]["content_hash"]),
            reconciliation_tolerance_bps=arguments.reconciliation_tolerance_bps,
        )
        action_hash = str(objects[("corporate_action_evidence", "all")]["content_hash"])
        canonical_listing_sids = set(canonical.index.get_level_values("listing_sid").astype(str))
        source_identity_by_listing = {
            listing_sid: tuple(sorted({*hashes, action_hash}))
            for listing_sid, hashes in bar_hashes_by_listing.items()
            if listing_sid in canonical_listing_sids
        }
        market_manifest = publish_market_daily_revision(
            object_root=object_root,
            manifest_root=manifest_root,
            dataset_key="market_daily_bar",
            frame=canonical,
            generation_fingerprint=market_generation_fingerprint,
            schema_fingerprint=market_schema_fingerprint,
            cleaning_version_fingerprint=cleaning_fingerprint,
            source_identity_by_subject=source_identity_by_listing,
            maximum_subjects_per_bucket=32,
        )
    else:
        canonical = _load_manifest_frame(object_root, market_manifest)
        provider_adjusted_close = bars.set_index(["listing_sid", "session_date"]).sort_index()[
            "provider_adj_close_evidence"
        ]
        reconciliation = _reconcile_provider_adjusted_close(
            canonical,
            provider_adjusted_close=provider_adjusted_close,
            tolerance_bps=arguments.reconciliation_tolerance_bps,
        )
        base_rows_removed = len(bars) - len(canonical)
    market_report = assess_dataset_revision(
        manifest=market_manifest,
        frame=canonical.reset_index(),
    )

    generated_calendar = XNYSCalendarGenerator().generate(
        market_manifest.coverage_start,
        market_manifest.coverage_end,
    )
    calendar_frame = pd.DataFrame(
        [
            {
                "calendar_key": generated_calendar.calendar_key,
                "session_date": item.session_date,
                "open_at_utc": item.open_at_utc,
                "close_at_utc": item.close_at_utc,
            }
            for item in generated_calendar.sessions
        ]
    ).set_index(["calendar_key", "session_date"])
    calendar_generation_fingerprint = sha256_hexdigest(
        {
            "library": generated_calendar.library_name,
            "version": generated_calendar.library_version,
            "coverage_start": generated_calendar.coverage_start,
            "coverage_end": generated_calendar.coverage_end,
        }
    )
    calendar_manifest = publish_dataset_revision(
        object_root=object_root,
        manifest_root=manifest_root,
        dataset_key="calendar_session",
        domain="calendar_session",
        subject_identity="calendar_key",
        time_axis="session_date",
        frame=calendar_frame,
        generation_fingerprint=calendar_generation_fingerprint,
        schema_fingerprint=sha256_hexdigest(contract_by_key["calendar_session"]),
        cleaning_version_fingerprint=sha256_hexdigest(
            {
                "library": generated_calendar.library_name,
                "version": generated_calendar.library_version,
            }
        ),
        source_identity_by_subject={"XNYS": (calendar_generation_fingerprint,)},
        maximum_subjects_per_bucket=32,
    )
    calendar_blockers = _calendar_blockers(calendar_frame.reset_index())

    engine = create_postgres_engine(arguments.database_url)
    repository = V024BaselineRepository(engine)
    try:
        import_snapshot_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:qualified-import:{qualified.semantic_fingerprint}",
        )
        with engine.connect() as connection:
            if (
                connection.scalar(
                    select(_IMPORT.c.import_snapshot_id).where(
                        _IMPORT.c.import_snapshot_id == import_snapshot_id
                    )
                )
                is None
            ):
                raise LookupError("Qualified import is not registered in the v0.24 database")
        revision_input = (
            RevisionInput(
                input_kind="qualified_import_snapshot",
                input_id=import_snapshot_id,
                input_fingerprint=qualified.content_hash,
                role="reviewed_historical_market_and_action_evidence",
                ordinal=0,
            ),
        )
        market_revision_id = repository.publish_dataset_revision(
            market_manifest,
            knowledge_cutoff_at=qualified.extracted_at,
            inputs=revision_input,
        )
        calendar_revision_id = repository.publish_dataset_revision(
            calendar_manifest,
            knowledge_cutoff_at=qualified.extracted_at,
            inputs=revision_input,
        )
        policy_fingerprint = sha256_hexdigest(
            {
                "contract": contract_document["daily_ohlcv_quality_policy"],
                "implementation_sha256": _file_hash(
                    Path("src/style_rotation/data/revision/quality.py").resolve()
                ),
                "provider_adjusted_close_role": "reference_disclosure_not_admission_authority",
            }
        )
        market_blockers = market_report.blocker_count
        market_assessment = _dataset_assessment(
            revision_id=market_revision_id,
            usage_profile="research_backtest",
            policy_key="daily_ohlcv_research_backtest_v0.24",
            policy_fingerprint=policy_fingerprint,
            blocker_count=market_blockers,
            findings={
                "revision_quality": _json_ready(asdict(market_report)),
                "provider_adjusted_close_reconciliation": reconciliation,
            },
            disclosure={
                "provider_adjusted_close": "evidence_only_absent_from_canonical",
                "provider_reference_disagreement_is_admission_blocker": False,
                "price_semantics": "system_forward_cumulative_total_return_ohlc",
                "base_rows_removed_without_prior_close": base_rows_removed,
            },
        )
        repository.record_dataset_assessment(market_assessment)
        calendar_assessment = _dataset_assessment(
            revision_id=calendar_revision_id,
            usage_profile="research_backtest",
            policy_key="calendar_session_research_v0.24",
            policy_fingerprint=sha256_hexdigest(contract_by_key["calendar_session"]),
            blocker_count=len(calendar_blockers),
            findings={"blockers": calendar_blockers},
            disclosure={
                "library": generated_calendar.library_name,
                "library_version": generated_calendar.library_version,
            },
        )
        repository.record_dataset_assessment(calendar_assessment)
        if market_blockers or calendar_blockers:
            print(
                json.dumps(
                    {
                        "status": "blocked_before_asset_pool",
                        "market_blockers": market_blockers,
                        "calendar_blockers": calendar_blockers,
                        "market_revision_id": str(market_revision_id),
                        "reconciliation": reconciliation,
                    },
                    sort_keys=True,
                )
            )
            return 2

        identities = _load_object(root, objects[("identity_map", "all")])
        if arguments.research_profile == "sp500_historical":
            membership = _membership_context(engine, "sp500_historical_free_research")
            activation_channel = "research_us_stock_sp500_historical"
            quality_policy_key = "historical_reconstruction_research_v0.24"
            result_grade = "research_grade_reconstructed"
            membership_disclosure = "evidence_backed_reconstruction"
        else:
            membership = _publish_etf_exact20_membership(
                repository,
                canonical,
                identities,
                import_snapshot_id=import_snapshot_id,
                knowledge_cutoff_at=qualified.extracted_at,
                coverage_end=research_end,
                qualified_import_hash=qualified.content_hash,
            )
            activation_channel = "research_us_etf_exact20"
            quality_policy_key = "reviewed_etf_universe_research_v0.24"
            result_grade = "research_grade_reviewed_etf_universe"
            membership_disclosure = "reviewed_universe_time_local_listing_start"
        asset_states, population_disclosure = _research_asset_states(
            engine,
            canonical,
            generated_calendar.sessions,
            membership_revision_id=membership["membership_revision_id"],
            asset_state_start=asset_state_start,
            evaluation_end=research_end,
        )
        benchmark = None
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
        ]
        if arguments.research_profile == "etf_exact20":
            benchmark = _resolve_spy_benchmark(identities, canonical)
            benchmark.update(
                {
                    "dataset_revision_id": str(market_revision_id),
                    "quality_assessment_id": str(market_assessment.quality_assessment_id),
                    "dataset_role": "benchmark_market",
                }
            )
            bindings.append(
                ResearchAssetBinding(
                    dataset_role="benchmark_market",
                    data_category="daily_ohlcv_market_bar",
                    dataset_key="market_daily_bar",
                    dataset_revision_id=market_revision_id,
                    quality_assessment_id=market_assessment.quality_assessment_id,
                )
            )
        else:
            active_benchmark = _active_etf_benchmark(engine)
            if active_benchmark is not None:
                benchmark_binding, benchmark = active_benchmark
                bindings.append(benchmark_binding)
        supplemental_bindings, supplemental_disclosure = (
            _active_supplemental_research_bindings(
                engine,
                activation_channel=activation_channel,
            )
        )
        bound_roles = {item.dataset_role for item in bindings}
        bindings.extend(
            item
            for item in supplemental_bindings
            if item.dataset_role not in bound_roles
        )
        disclosure = {
            "result_grade": result_grade,
            "provider_pit_claim": False,
            "historical_membership": membership_disclosure,
            "asset_state_rule": (
                "time_local_member_intersection_with_objectively_usable_market_data"
            ),
            "configuration_readiness_owner": "experiment_runtime",
            "fixed_warmup_sessions": None,
            "full_lifetime_history_required": False,
            "post_membership_or_post_listing_history_required": False,
            "population": population_disclosure,
            "scope": _membership_scope(engine, membership["membership_revision_id"]),
            "provider_adjusted_close_reconciliation": reconciliation,
        }
        if benchmark is not None:
            disclosure["benchmark"] = benchmark
            disclosure["benchmark_binding_rule"] = "exact_spy_identity_and_passed_market_revision"
        if "defense_inputs" in supplemental_disclosure:
            disclosure["defense_inputs"] = supplemental_disclosure["defense_inputs"]
        publication = repository.publish_research_asset_pool(
            universe_definition_id=membership["universe_definition_id"],
            membership_revision_id=membership["membership_revision_id"],
            bindings=tuple(bindings),
            asset_states=asset_states,
            knowledge_cutoff_at=qualified.extracted_at,
            coverage_start=min(item.effective_from for item in asset_states),
            coverage_end=research_end,
            disclosure_document=disclosure,
            activation_channel=activation_channel,
            quality_policy_key=quality_policy_key,
        )
        generation = _activate(
            repository,
            engine,
            publication.asset_pool_revision_id,
            activation_channel=activation_channel,
        )
        stock_benchmark_upgrade = None
        if arguments.research_profile == "etf_exact20":
            assert benchmark is not None
            stock_benchmark_upgrade = _upgrade_stock_research_benchmark(
                repository,
                engine,
                benchmark_binding=bindings[-1],
                benchmark=benchmark,
                knowledge_cutoff_at=qualified.extracted_at,
            )
        result = {
            "status": "research_asset_pool_active",
            "market_revision_id": str(market_revision_id),
            "calendar_revision_id": str(calendar_revision_id),
            "asset_pool_revision_id": str(publication.asset_pool_revision_id),
            "quality_gate_id": str(publication.quality_gate_id),
            "head_generation": generation,
            "activation_channel": activation_channel,
            "research_profile": arguments.research_profile,
            "canonical_row_count": market_manifest.row_count,
            "canonical_listing_count": canonical.index.get_level_values("listing_sid").nunique(),
            "asset_state_interval_count": publication.asset_state_count,
            "coverage_start": min(item.effective_from for item in asset_states).isoformat(),
            "coverage_end": research_end.isoformat(),
            "population": population_disclosure,
            "reconciliation": reconciliation,
            "benchmark": benchmark,
            "stock_benchmark_upgrade": stock_benchmark_upgrade,
        }
        report_path = canonical_root / (
            "wp2.1-acceptance.json"
            if arguments.research_profile == "sp500_historical"
            else "wp2.2-acceptance.json"
        )
        _write_json(report_path, result)
        print(json.dumps(result, sort_keys=True))
    finally:
        engine.dispose()
    return 0


def _load_market_evidence(
    root: Path,
    objects: dict[tuple[str, str], dict[str, Any]],
    research_end: date,
) -> tuple[pd.DataFrame, dict[str, set[str]]]:
    frames: list[pd.DataFrame] = []
    hashes: dict[str, set[str]] = {}
    for (role, _partition), document in sorted(objects.items()):
        if role != "market_daily_legacy_evidence":
            continue
        frame = _load_object(root, document)
        frame["session_date"] = pd.to_datetime(frame["session_date"])
        frame = frame.loc[frame["session_date"] <= pd.Timestamp(research_end)].copy()
        if frame.empty:
            continue
        frame["_bar_object_hash"] = str(document["content_hash"])
        for listing_sid in frame["listing_sid"].astype(str).unique():
            hashes.setdefault(listing_sid, set()).add(str(document["content_hash"]))
        frames.append(frame)
    if not frames:
        raise ValueError("Qualified import has no market rows in the research window")
    return pd.concat(frames, ignore_index=True), hashes


def _build_canonical(
    bars: pd.DataFrame,
    identities: pd.DataFrame,
    actions: pd.DataFrame,
    *,
    source_as_of_at: datetime,
    action_object_hash: str,
    reconciliation_tolerance_bps: float,
) -> tuple[pd.DataFrame, dict[str, Any], int]:
    identity_currency = identities.set_index("listing_sid")["currency"].astype(str)
    bars["listing_sid"] = bars["listing_sid"].astype(str)
    bars["security_sid"] = bars["security_sid"].astype(str)
    bars["currency"] = bars["listing_sid"].map(identity_currency)
    actions = actions.copy()
    actions["listing_sid"] = actions["listing_sid"].astype(str)
    actions["effective_date"] = pd.to_datetime(actions["effective_date"])
    action_fields = ["cash_dividend", "capital_gain_distribution", "split_ratio"]
    actions = actions[["listing_sid", "effective_date", *action_fields]]
    bars = bars.merge(
        actions,
        how="left",
        left_on=["listing_sid", "session_date"],
        right_on=["listing_sid", "effective_date"],
        validate="one_to_one",
    ).drop(columns=["effective_date"])
    bars[action_fields] = bars[action_fields].fillna(0.0)
    for field in action_fields:
        bars[field] = pd.to_numeric(bars[field], errors="raise")
    bars = bars.sort_values(["listing_sid", "session_date"], kind="mergesort")
    drop_indices: list[int] = []
    for _listing_sid, rows in bars.groupby("listing_sid", sort=True):
        for index, row in rows.iterrows():
            if (
                float(row["cash_dividend"]) == 0.0
                and float(row["capital_gain_distribution"]) == 0.0
            ):
                break
            drop_indices.append(int(index))
    if drop_indices:
        bars = bars.drop(index=drop_indices)
    bars["close_as_traded"] = _as_traded_close(bars)
    bars["source_as_of_at"] = source_as_of_at
    bars["source_row_fingerprint"] = _source_row_fingerprints(
        bars,
        action_object_hash=action_object_hash,
    )
    panel = bars.set_index(["listing_sid", "session_date"]).sort_index()
    provider_adjusted_close = pd.to_numeric(panel["provider_adj_close_evidence"], errors="coerce")
    canonical = build_total_return_panel(panel)
    reconciliation = _reconcile_provider_adjusted_close(
        canonical,
        provider_adjusted_close=provider_adjusted_close,
        tolerance_bps=reconciliation_tolerance_bps,
    )
    canonical = canonical.drop(
        columns=[
            "legacy_asset_id",
            "provider_adj_close_evidence",
            "legacy_adjustment_factor_evidence",
            "_bar_object_hash",
        ],
        errors="ignore",
    )
    missing = sorted(set(MARKET_FIELDS).difference(canonical.columns))
    if missing:
        raise ValueError(f"Canonical market frame is missing fields: {missing}")
    return canonical[list(MARKET_FIELDS)], reconciliation, len(drop_indices)


def _as_traded_close(frame: pd.DataFrame) -> pd.Series:
    values = pd.Series(index=frame.index, dtype="float64")
    for _listing_sid, rows in frame.groupby("listing_sid", sort=True):
        factor = 1.0
        for index in reversed(rows.index.tolist()):
            values.at[index] = float(frame.at[index, "close_provider_split_normalized"]) * factor
            ratio = float(frame.at[index, "split_ratio"])
            if ratio > 0:
                factor *= ratio
    return values


def _source_row_fingerprints(
    frame: pd.DataFrame,
    *,
    action_object_hash: str,
) -> tuple[str, ...]:
    fields = (
        "listing_sid",
        "security_sid",
        "session_date",
        "open_provider_split_normalized",
        "high_provider_split_normalized",
        "low_provider_split_normalized",
        "close_provider_split_normalized",
        "volume_provider_split_normalized",
        "cash_dividend",
        "capital_gain_distribution",
        "split_ratio",
        "_bar_object_hash",
    )
    result: list[str] = []
    for values in frame[list(fields)].itertuples(index=False, name=None):
        document = "\x1f".join(
            value.isoformat() if hasattr(value, "isoformat") else repr(value) for value in values
        )
        result.append(hashlib.sha256(f"{document}\x1f{action_object_hash}".encode()).hexdigest())
    return tuple(result)


def _reconcile_provider_adjusted_close(
    frame: pd.DataFrame,
    *,
    provider_adjusted_close: pd.Series,
    tolerance_bps: float,
) -> dict[str, Any]:
    differences: list[np.ndarray] = []
    over_tolerance: list[dict[str, Any]] = []
    distribution_difference_count = 0
    no_distribution_difference_count = 0
    for listing_sid, rows in frame.groupby(level="listing_sid", sort=True):
        provider = provider_adjusted_close.reindex(rows.index)
        provider_return = provider.pct_change(fill_method=None).to_numpy(dtype=float)
        system_return = pd.to_numeric(rows["period_return"], errors="coerce").to_numpy(dtype=float)
        delta = np.abs(provider_return - system_return) * 10_000.0
        differences.append(delta[np.isfinite(delta)])
        for position in np.flatnonzero(np.isfinite(delta) & (delta > tolerance_bps)):
            cash_dividend = float(rows.iloc[position]["cash_dividend"])
            capital_gain = float(rows.iloc[position]["capital_gain_distribution"])
            has_distribution = cash_dividend != 0.0 or capital_gain != 0.0
            if has_distribution:
                distribution_difference_count += 1
            else:
                no_distribution_difference_count += 1
            over_tolerance.append(
                {
                    "listing_sid": str(listing_sid),
                    "session_date": rows.index[position][1].date().isoformat(),
                    "absolute_difference_bps": float(delta[position]),
                    "cash_dividend": cash_dividend,
                    "capital_gain_distribution": capital_gain,
                }
            )
    combined = np.concatenate(differences) if differences else np.array([], dtype=float)
    largest = sorted(
        over_tolerance,
        key=lambda item: float(item["absolute_difference_bps"]),
        reverse=True,
    )[:20]
    return {
        "comparison": "period_total_return_bps_not_adjusted_price_level",
        "admission_role": "reference_disclosure_not_admission_authority",
        "tolerance_bps": tolerance_bps,
        "compared_return_count": int(combined.size),
        "over_tolerance_count": int((combined > tolerance_bps).sum()),
        "over_tolerance_with_distribution_count": distribution_difference_count,
        "over_tolerance_without_distribution_count": no_distribution_difference_count,
        "largest_differences": largest,
        "maximum_absolute_difference_bps": (None if not combined.size else float(combined.max())),
        "p99_absolute_difference_bps": (
            None if not combined.size else float(np.quantile(combined, 0.99))
        ),
    }


def _research_asset_states(
    engine: Any,
    canonical: pd.DataFrame,
    sessions: tuple[Any, ...],
    *,
    membership_revision_id: uuid.UUID,
    asset_state_start: date,
    evaluation_end: date,
) -> tuple[tuple[ResearchAssetStateRow, ...], dict[str, Any]]:
    calendar = pd.DatetimeIndex(item.session_date for item in sessions)
    evaluation_mask = (calendar >= pd.Timestamp(asset_state_start)) & (
        calendar <= pd.Timestamp(evaluation_end)
    )
    evaluation_calendar = calendar[evaluation_mask]
    evaluation_positions = {value.date(): index for index, value in enumerate(evaluation_calendar)}
    market = canonical.reset_index()
    market_groups = {
        str(security_sid): group
        for security_sid, group in market.groupby("security_sid", sort=True)
    }
    listing_by_security = {
        security_sid: str(group.iloc[0]["listing_sid"])
        for security_sid, group in market_groups.items()
    }
    usable_by_security: dict[str, set[date]] = {}
    for security_sid, group in market_groups.items():
        observed = set(pd.to_datetime(group["session_date"]).dt.date)
        usable_by_security[security_sid] = observed
    with engine.connect() as connection:
        membership_rows = connection.execute(
            text(
                "SELECT security_sid,effective_from,effective_to "
                "FROM data.universe_membership_interval "
                "WHERE membership_revision_id=:membership_revision_id "
                "ORDER BY security_sid,effective_from"
            ),
            {"membership_revision_id": membership_revision_id},
        ).mappings()
        membership = [dict(item) for item in membership_rows]
    asset_states: list[ResearchAssetStateRow] = []
    expected_count = np.zeros(len(evaluation_calendar), dtype=np.int64)
    usable_count = np.zeros(len(evaluation_calendar), dtype=np.int64)
    excluded_security: set[str] = set()
    partially_available_security: set[str] = set()
    temporary_frozen_gap_session_count = 0
    for interval in membership:
        security_sid = str(interval["security_sid"])
        start = max(interval["effective_from"], asset_state_start)
        end_exclusive = min(
            interval["effective_to"] or evaluation_end + timedelta(days=1),
            evaluation_end + timedelta(days=1),
        )
        interval_dates = [
            value.date()
            for value in evaluation_calendar
            if value.date() >= start and value.date() < end_exclusive
        ]
        if not interval_dates:
            continue
        for session_date in interval_dates:
            expected_count[evaluation_positions[session_date]] += 1
        usable = usable_by_security.get(security_sid, set())
        usable_dates = [value for value in interval_dates if value in usable]
        if not usable_dates:
            excluded_security.add(security_sid)
            continue
        if len(usable_dates) != len(interval_dates):
            partially_available_security.add(security_sid)
        for session_date in usable_dates:
            usable_count[evaluation_positions[session_date]] += 1
        listing_sid = uuid.UUID(listing_by_security[security_sid])
        first_usable, last_usable = min(usable_dates), max(usable_dates)
        semantic_rows: list[
            tuple[date, tuple[bool, bool, str, tuple[str, ...]]]
        ] = []
        for session_date in interval_dates:
            semantic: tuple[bool, bool, str, tuple[str, ...]]
            if session_date in usable:
                semantic = (
                    True,
                    True,
                    "system_total_return_close_available",
                    (),
                )
            elif first_usable < session_date < last_usable:
                # A missing observation bracketed by legal prices is a temporary
                # execution freeze.  It remains outside the rankable population,
                # while an existing holding is valued at its last legal close.
                semantic = (
                    False,
                    False,
                    "frozen_last_legal_close",
                    ("temporary_missing_market_bar",),
                )
                temporary_frozen_gap_session_count += 1
            else:
                # Before the first or after the last legal observation there is
                # no evidence that permits carrying a position indefinitely.
                continue
            semantic_rows.append((session_date, semantic))
        for first, last, semantic in _contiguous_semantic_session_runs(
            semantic_rows,
            evaluation_positions,
        ):
            last_position = evaluation_positions[last]
            effective_to = (
                evaluation_calendar[last_position + 1].date()
                if last_position + 1 < len(evaluation_calendar)
                else evaluation_end + timedelta(days=1)
            )
            asset_states.append(
                ResearchAssetStateRow(
                    security_sid=uuid.UUID(security_sid),
                    listing_sid=listing_sid,
                    effective_from=first,
                    effective_to=effective_to,
                    has_usable_market_data=semantic[0],
                    is_tradable=semantic[1],
                    valuation_state=semantic[2],
                    reason_codes=semantic[3],
                )
            )
    ratios = np.divide(
        usable_count,
        expected_count,
        out=np.zeros_like(usable_count, dtype=float),
        where=expected_count > 0,
    )
    disclosure = {
        "evaluation_session_count": len(evaluation_calendar),
        "membership_security_count": len({str(item["security_sid"]) for item in membership}),
        "canonical_listing_count": len(listing_by_security),
        "fully_excluded_security_count": len(excluded_security),
        "partially_available_security_count": len(partially_available_security),
        "temporary_frozen_gap_session_count": temporary_frozen_gap_session_count,
        "excluded_security_sample": sorted(excluded_security)[:30],
        "daily_usable_member_coverage": {
            "minimum": float(ratios.min()),
            "median": float(np.median(ratios)),
            "average": float(ratios.mean()),
            "maximum": float(ratios.max()),
        },
        "coverage_is_inventory_disclosure_not_a_pit_claim": True,
    }
    return tuple(asset_states), disclosure


def _contiguous_semantic_session_runs(
    values: list[tuple[date, tuple[bool, bool, str, tuple[str, ...]]]],
    positions: dict[date, int],
) -> list[tuple[date, date, tuple[bool, bool, str, tuple[str, ...]]]]:
    if not values:
        return []
    runs: list[tuple[date, date, tuple[bool, bool, str, tuple[str, ...]]]] = []
    first, previous, semantic = values[0][0], values[0][0], values[0][1]
    for session_date, next_semantic in values[1:]:
        contiguous = positions[session_date] == positions[previous] + 1
        if not contiguous or next_semantic != semantic:
            runs.append((first, previous, semantic))
            first, semantic = session_date, next_semantic
        previous = session_date
    runs.append((first, previous, semantic))
    return runs


def _membership_context(engine: Any, universe_key: str) -> dict[str, uuid.UUID]:
    with engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    "SELECT u.universe_definition_id,m.membership_revision_id "
                    "FROM catalog.universe_definition u "
                    "JOIN data.membership_revision m USING(universe_definition_id) "
                    "WHERE u.universe_key=:universe_key "
                    "ORDER BY m.created_at DESC LIMIT 1"
                ),
                {"universe_key": universe_key},
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        raise LookupError("Imported v0.24 historical Membership revision is missing")
    return {
        "universe_definition_id": row["universe_definition_id"],
        "membership_revision_id": row["membership_revision_id"],
    }


def _publish_etf_exact20_membership(
    repository: V024BaselineRepository,
    canonical: pd.DataFrame,
    identities: pd.DataFrame,
    *,
    import_snapshot_id: uuid.UUID,
    knowledge_cutoff_at: datetime,
    coverage_end: date,
    qualified_import_hash: str,
) -> dict[str, uuid.UUID]:
    identity_rows = identities.copy()
    identity_rows["security_sid"] = identity_rows["security_sid"].astype(str)
    symbols = sorted(identity_rows["provider_symbol"].astype(str).str.upper().unique())
    if len(symbols) != len(identity_rows):
        raise ValueError("ETF source universe requires one unique provider symbol per Security")
    market = canonical.reset_index()
    first_session_by_security = {
        str(security_sid): pd.Timestamp(group["session_date"].min()).date()
        for security_sid, group in market.groupby("security_sid", sort=True)
    }
    if set(identity_rows["security_sid"]) != set(first_session_by_security):
        raise ValueError("ETF identity population and canonical Market population differ")
    members = tuple(
        FixedMembershipRow(
            security_sid=uuid.UUID(str(item.security_sid)),
            effective_from=first_session_by_security[str(item.security_sid)],
            effective_to=None,
            source_fingerprint=sha256_hexdigest(
                {
                    "qualified_import_hash": qualified_import_hash,
                    "security_sid": str(item.security_sid),
                    "provider_symbol": str(item.provider_symbol).upper(),
                    "membership_start": first_session_by_security[str(item.security_sid)],
                }
            ),
        )
        for item in identity_rows.sort_values("security_sid").itertuples(index=False)
    )
    publication = repository.publish_fixed_membership(
        universe_key="us_etf_exact20_research",
        methodology_document={
            "selection": "reviewed_source_universe",
            "members": symbols,
            "scope": _identity_scope(identity_rows),
            "time_local_entry": "first_supported_market_session_per_security",
            "full_lifetime_history_required": False,
            "membership_is_market_index_claim": False,
            "provider_pit_claim": False,
        },
        members=members,
        knowledge_cutoff_at=knowledge_cutoff_at,
        coverage_end=coverage_end,
        qualified_import_snapshot_id=import_snapshot_id,
    )
    return {
        "universe_definition_id": publication.universe_definition_id,
        "membership_revision_id": publication.membership_revision_id,
    }


def _resolve_spy_benchmark(
    identities: pd.DataFrame,
    canonical: pd.DataFrame,
) -> dict[str, Any]:
    candidates = identities.loc[identities["provider_symbol"].astype(str).str.upper() == "SPY"]
    if len(candidates) != 1:
        raise ValueError("The ETF evidence must resolve exactly one SPY benchmark Security")
    row = candidates.iloc[0]
    security_sid = str(row["security_sid"])
    listing_sid = str(row["listing_sid"])
    market = canonical.reset_index()
    observed = market.loc[
        (market["security_sid"].astype(str) == security_sid)
        & (market["listing_sid"].astype(str) == listing_sid)
    ]
    if observed.empty:
        raise ValueError("Resolved SPY benchmark has no canonical Market observations")
    return {
        "benchmark_key": "spy_total_return",
        "security_key": "spy",
        "security_sid": security_sid,
        "listing_sid": listing_sid,
        "provider_symbol": "SPY",
        "price_field": "close_adj",
        "return_semantics": "system_total_return_close_adj",
        "cost_policy": "frictionless",
        "coverage_start": pd.Timestamp(observed["session_date"].min()).date().isoformat(),
        "coverage_end": pd.Timestamp(observed["session_date"].max()).date().isoformat(),
    }


def _upgrade_stock_research_benchmark(
    repository: V024BaselineRepository,
    engine: Any,
    *,
    benchmark_binding: ResearchAssetBinding,
    benchmark: dict[str, Any],
    knowledge_cutoff_at: datetime,
) -> dict[str, Any]:
    target_channel = "research_us_stock_sp500_historical"
    with engine.connect() as connection:
        current = (
            connection.execute(
                select(_HEAD, _RELEASE)
                .join(
                    _RELEASE,
                    _RELEASE.c.asset_pool_revision_id == _HEAD.c.asset_pool_revision_id,
                )
                .where(
                    _HEAD.c.usage_profile == "research_backtest",
                    _HEAD.c.activation_channel == target_channel,
                )
            )
            .mappings()
            .one_or_none()
        )
        if current is None:
            current = (
                connection.execute(
                    select(_HEAD, _RELEASE)
                    .join(
                        _RELEASE,
                        _RELEASE.c.asset_pool_revision_id == _HEAD.c.asset_pool_revision_id,
                    )
                    .where(
                        _HEAD.c.usage_profile == "research_backtest",
                        _HEAD.c.activation_channel == "research_default",
                    )
                )
                .mappings()
                .one_or_none()
            )
        if current is None:
            raise LookupError("The default stock research Asset Pool is not active")
        binding_rows = tuple(
            connection.execute(
                select(_BINDING).where(
                    _BINDING.c.data_binding_set_id == current["data_binding_set_id"]
                )
            ).mappings()
        )
        for item in binding_rows:
            if (
                item["dataset_role"] == "benchmark_market"
                and item["dataset_revision_id"] == benchmark_binding.dataset_revision_id
                and item["quality_assessment_id"] == benchmark_binding.quality_assessment_id
            ):
                return {
                    "status": "already_bound",
                    "asset_pool_revision_id": str(current["asset_pool_revision_id"]),
                    "head_generation": int(current["generation"]),
                }
        gate = (
            connection.execute(
                select(_GATE).where(_GATE.c.quality_gate_id == current["quality_gate_id"])
            )
            .mappings()
            .one()
        )
        asset_state_rows = tuple(
            connection.execute(
                select(_ASSET_STATE).where(
                    _ASSET_STATE.c.asset_pool_revision_id == current["asset_pool_revision_id"]
                )
            ).mappings()
        )
    bindings = tuple(
        ResearchAssetBinding(
            dataset_role=str(item["dataset_role"]),
            data_category=str(item["data_category"]),
            dataset_key=str(item["dataset_key"]),
            dataset_revision_id=item["dataset_revision_id"],
            quality_assessment_id=item["quality_assessment_id"],
        )
        for item in binding_rows
        if item["dataset_role"] != "benchmark_market"
    ) + (benchmark_binding,)
    asset_states = tuple(
        ResearchAssetStateRow(
            security_sid=item["security_sid"],
            listing_sid=item["listing_sid"],
            effective_from=item["effective_from"],
            effective_to=item["effective_to"],
            reason_codes=tuple(item["reason_codes"]),
            is_member=bool(item["is_member"]),
            has_usable_market_data=bool(item["has_usable_market_data"]),
            is_tradable=bool(item["is_tradable"]),
            valuation_state=str(item["valuation_state"]),
        )
        for item in asset_state_rows
    )
    disclosure = dict(gate["disclosure_document"])
    disclosure["benchmark"] = benchmark
    disclosure["benchmark_binding_rule"] = "exact_spy_identity_and_passed_market_revision"
    disclosure["scope"] = _membership_scope(engine, current["membership_revision_id"])
    publication = repository.publish_research_asset_pool(
        universe_definition_id=current["universe_definition_id"],
        membership_revision_id=current["membership_revision_id"],
        bindings=bindings,
        asset_states=asset_states,
        knowledge_cutoff_at=max(current["knowledge_cutoff_at"], knowledge_cutoff_at),
        coverage_start=current["coverage_start"],
        coverage_end=current["coverage_end"],
        disclosure_document=disclosure,
        activation_channel=target_channel,
        quality_policy_key=str(gate["policy_key"]),
    )
    generation = _activate(
        repository,
        engine,
        publication.asset_pool_revision_id,
        activation_channel=target_channel,
    )
    with engine.begin() as connection:
        connection.execute(
            _HEAD.delete().where(
                _HEAD.c.usage_profile == "research_backtest",
                _HEAD.c.activation_channel == "research_default",
            )
        )
    return {
        "status": "benchmark_bound",
        "asset_pool_revision_id": str(publication.asset_pool_revision_id),
        "quality_gate_id": str(publication.quality_gate_id),
        "head_generation": generation,
    }


def _active_etf_benchmark(
    engine: Any,
) -> tuple[ResearchAssetBinding, dict[str, Any]] | None:
    with engine.connect() as connection:
        row = (
            connection.execute(
                select(_BINDING, _GATE.c.disclosure_document)
                .select_from(_HEAD)
                .join(
                    _RELEASE,
                    _RELEASE.c.asset_pool_revision_id == _HEAD.c.asset_pool_revision_id,
                )
                .join(
                    _BINDING,
                    _BINDING.c.data_binding_set_id == _RELEASE.c.data_binding_set_id,
                )
                .join(_GATE, _GATE.c.quality_gate_id == _RELEASE.c.quality_gate_id)
                .where(
                    _HEAD.c.usage_profile == "research_backtest",
                    _HEAD.c.activation_channel == "research_us_etf_exact20",
                    _BINDING.c.dataset_role == "benchmark_market",
                    _GATE.c.admission_status == "passed",
                )
            )
            .mappings()
            .one_or_none()
        )
    if row is None:
        return None
    benchmark = dict(row["disclosure_document"].get("benchmark", {}))
    if benchmark.get("benchmark_key") != "spy_total_return":
        raise ValueError("The active ETF benchmark disclosure is not exact SPY total return")
    return (
        ResearchAssetBinding(
            dataset_role=str(row["dataset_role"]),
            data_category=str(row["data_category"]),
            dataset_key=str(row["dataset_key"]),
            dataset_revision_id=row["dataset_revision_id"],
            quality_assessment_id=row["quality_assessment_id"],
        ),
        benchmark,
    )


def _active_supplemental_research_bindings(
    engine: Any,
    *,
    activation_channel: str,
) -> tuple[tuple[ResearchAssetBinding, ...], dict[str, Any]]:
    """Carry active downstream-approved roles across a base Asset-state refresh."""

    base_roles = {"benchmark_market", "calendar", "valuation_market"}
    with engine.connect() as connection:
        release = (
            connection.execute(
                select(_RELEASE, _GATE.c.disclosure_document)
                .select_from(_HEAD)
                .join(
                    _RELEASE,
                    _RELEASE.c.asset_pool_revision_id == _HEAD.c.asset_pool_revision_id,
                )
                .join(_GATE, _GATE.c.quality_gate_id == _RELEASE.c.quality_gate_id)
                .where(
                    _HEAD.c.usage_profile == "research_backtest",
                    _HEAD.c.activation_channel == activation_channel,
                    _GATE.c.admission_status == "passed",
                    _GATE.c.blocker_count == 0,
                )
            )
            .mappings()
            .one_or_none()
        )
        if release is None:
            return (), {}
        rows = tuple(
            connection.execute(
                select(_BINDING)
                .where(_BINDING.c.data_binding_set_id == release["data_binding_set_id"])
                .order_by(_BINDING.c.dataset_role)
            ).mappings()
        )
    return (
        tuple(
            ResearchAssetBinding(
                dataset_role=str(item["dataset_role"]),
                data_category=str(item["data_category"]),
                dataset_key=str(item["dataset_key"]),
                dataset_revision_id=item["dataset_revision_id"],
                quality_assessment_id=item["quality_assessment_id"],
            )
            for item in rows
            if item["dataset_role"] not in base_roles
        ),
        dict(release["disclosure_document"] or {}),
    )


def _identity_scope(identities: pd.DataFrame) -> dict[str, Any]:
    return {
        "market_keys": sorted(identities["market_key"].astype(str).unique()),
        "venue_mics": sorted(identities["venue_mic"].astype(str).unique()),
        "currencies": sorted(identities["currency"].astype(str).unique()),
        "calendar_keys": sorted(identities["calendar_key"].astype(str).unique()),
        "instrument_families": sorted(
            identities["instrument_family"].astype(str).unique()
        ),
    }


def _membership_scope(engine: Any, membership_revision_id: uuid.UUID) -> dict[str, Any]:
    with engine.connect() as connection:
        rows = tuple(
            connection.execute(
                select(
                    _SECURITY.c.security_sid,
                    _SECURITY.c.instrument_family,
                    _LISTING.c.market_key,
                    _LISTING.c.venue_mic,
                    _LISTING.c.currency,
                    _LISTING.c.calendar_key,
                )
                .join(
                    _MEMBERSHIP_INTERVAL,
                    _MEMBERSHIP_INTERVAL.c.security_sid == _SECURITY.c.security_sid,
                )
                .outerjoin(_LISTING, _LISTING.c.security_sid == _SECURITY.c.security_sid)
                .where(_MEMBERSHIP_INTERVAL.c.membership_revision_id == membership_revision_id)
            ).mappings()
        )
    if not rows:
        raise LookupError("Cannot derive scope for an empty Membership revision")
    return {
        "market_keys": sorted(
            {str(item["market_key"]) for item in rows if item["market_key"] is not None}
        ),
        "venue_mics": sorted(
            {str(item["venue_mic"]) for item in rows if item["venue_mic"] is not None}
        ),
        "currencies": sorted(
            {str(item["currency"]) for item in rows if item["currency"] is not None}
        ),
        "calendar_keys": sorted(
            {str(item["calendar_key"]) for item in rows if item["calendar_key"] is not None}
        ),
        "instrument_families": sorted(
            {str(item["instrument_family"]) for item in rows}
        ),
        "membership_security_count": len({str(item["security_sid"]) for item in rows}),
        "unresolved_listing_security_count": len(
            {str(item["security_sid"]) for item in rows if item["venue_mic"] is None}
        ),
    }


def _dataset_assessment(
    *,
    revision_id: uuid.UUID,
    usage_profile: Literal["research_backtest", "production_current"],
    policy_key: str,
    policy_fingerprint: str,
    blocker_count: int,
    findings: dict[str, Any],
    disclosure: dict[str, Any],
) -> DatasetAssessment:
    identity = sha256_hexdigest(
        {
            "revision_id": revision_id,
            "usage_profile": usage_profile,
            "policy_fingerprint": policy_fingerprint,
            "findings": findings,
            "disclosure": disclosure,
        }
    )
    return DatasetAssessment(
        quality_assessment_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:dataset-assessment:{identity}",
        ),
        dataset_revision_id=revision_id,
        usage_profile=usage_profile,
        policy_key=policy_key,
        policy_fingerprint=policy_fingerprint,
        admission_status="passed" if blocker_count == 0 else "blocked",
        blocker_count=blocker_count,
        finding_document=findings,
        disclosure_document=disclosure,
        assessed_at=datetime.now(UTC),
    )


def _calendar_blockers(frame: pd.DataFrame) -> list[str]:
    blockers: list[str] = []
    if frame.duplicated(["calendar_key", "session_date"]).any():
        blockers.append("duplicate_calendar_session")
    opens = pd.to_datetime(frame["open_at_utc"], utc=True, errors="coerce")
    closes = pd.to_datetime(frame["close_at_utc"], utc=True, errors="coerce")
    if opens.isna().any() or closes.isna().any() or (opens >= closes).any():
        blockers.append("invalid_calendar_session_times")
    return blockers


def _activate(
    repository: V024BaselineRepository,
    engine: Any,
    asset_pool_revision_id: uuid.UUID,
    *,
    activation_channel: str,
) -> int:
    with engine.connect() as connection:
        current = (
            connection.execute(
                select(_HEAD).where(
                    _HEAD.c.usage_profile == "research_backtest",
                    _HEAD.c.activation_channel == activation_channel,
                )
            )
            .mappings()
            .one_or_none()
        )
    if current is not None and current["asset_pool_revision_id"] == asset_pool_revision_id:
        return int(current["generation"])
    return repository.compare_and_swap_asset_pool_head(
        usage_profile="research_backtest",
        activation_channel=activation_channel,
        asset_pool_revision_id=asset_pool_revision_id,
        expected_generation=None if current is None else int(current["generation"]),
    )


def _find_matching_market_manifest(
    manifest_root: Path,
    *,
    generation_fingerprint: str,
    schema_fingerprint: str,
    cleaning_fingerprint: str,
) -> DatasetRevisionManifest | None:
    if not manifest_root.exists():
        return None
    matches: list[DatasetRevisionManifest] = []
    for path in manifest_root.rglob("*.json"):
        try:
            manifest = DatasetRevisionManifest.model_validate_json(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if (
            manifest.dataset_key == "market_daily_bar"
            and manifest.generation_fingerprint == generation_fingerprint
            and manifest.schema_fingerprint == schema_fingerprint
            and manifest.cleaning_version_fingerprint == cleaning_fingerprint
        ):
            matches.append(manifest)
    if len(matches) > 1:
        raise ValueError("Multiple canonical Market manifests match one generation")
    return matches[0] if matches else None


def _load_manifest_frame(
    object_root: Path,
    manifest: DatasetRevisionManifest,
) -> pd.DataFrame:
    frames: list[pd.DataFrame] = []
    for partition in manifest.partitions:
        path = object_root / partition.relative_object_path
        _verify_file(path, partition.payload_hash, partition.byte_count)
        frame = pd.read_parquet(path)
        if len(frame) != partition.row_count:
            raise ValueError(f"Canonical partition row count differs: {path}")
        frames.append(frame)
    if not frames:
        raise ValueError("Canonical Market manifest contains no partitions")
    result = pd.concat(frames, ignore_index=True)
    axes = [manifest.subject_identity, manifest.time_axis]
    if not set(axes) <= set(result.columns):
        raise ValueError("Canonical Market partition omits its identity axes")
    result = result.set_index(axes).sort_index()
    if len(result) != manifest.row_count or result.index.has_duplicates:
        raise ValueError("Canonical Market manifest payload does not match its row identity")
    return result


def _load_object(root: Path, document: dict[str, Any]) -> pd.DataFrame:
    path = root / document["object_uri"]
    _verify_file(path, str(document["content_hash"]), int(document["byte_count"]))
    frame = pd.read_parquet(path)
    if len(frame) != int(document["row_count"]):
        raise ValueError(f"Qualified import object row count differs: {path}")
    return frame


def _verify_file(path: Path, expected_hash: str, expected_bytes: int) -> None:
    if not path.is_file() or path.stat().st_size != expected_bytes:
        raise ValueError(f"Evidence object size differs: {path}")
    if _file_hash(path) != expected_hash:
        raise ValueError(f"Evidence object hash differs: {path}")


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_ready(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    if isinstance(value, (date, datetime, uuid.UUID)):
        return str(value)
    return value


def _write_json(path: Path, document: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == payload:
        return
    path.write_text(payload, encoding="utf-8")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--qualified-import", type=Path, required=True)
    parser.add_argument(
        "--research-profile",
        choices=("sp500_historical", "etf_exact20"),
        default="sp500_historical",
    )
    parser.add_argument(
        "--contract",
        type=Path,
        default=Path("v0.24/catalogs/data_contracts.v0.24.0.json"),
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("data/v024/canonical-research"),
    )
    parser.add_argument("--asset-state-start", type=date.fromisoformat)
    parser.add_argument("--research-end", type=date.fromisoformat, default=date.max)
    parser.add_argument("--reconciliation-tolerance-bps", type=float, default=5.0)
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
