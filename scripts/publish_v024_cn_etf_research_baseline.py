"""Publish the reviewed v0.24 mainland-China ETF research baseline.

The command consumes only the user's curated AkShare/Sina history and the
official-oracle Industry6 correction. Yahoo and BaoStock are intentionally not
publication inputs. Research labels select a human-reviewed pool but never
participate in market-environment routing.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import uuid
from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import exchange_calendars as xcals
import pandas as pd
from sqlalchemy import insert, select

from style_rotation.config.current_release import (
    current_contract_component_sha256,
    current_release_manifest,
)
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
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.revision.contracts import (
    publish_dataset_revision,
    publish_market_daily_revision,
)
from style_rotation.data.revision.quality import assess_dataset_revision
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.persistence.v024_schema import V024_METADATA

_SECURITY = V024_METADATA.tables["catalog.security"]
_LISTING = V024_METADATA.tables["catalog.listing"]
_IDENTIFIER = V024_METADATA.tables["catalog.identifier_interval"]
_HEAD = V024_METADATA.tables["data.asset_pool_head"]

_STYLE_SOURCE = Path("experiments/aetf_v02/data/style_panel.parquet")
_INDUSTRY_SOURCE = Path(
    "experiments/aetf_industry_v07/data/industry_panel_oracle_adjusted.parquet"
)
_UNIVERSE_SOURCE = Path("manifests/aetf00_p0/universe.v1.json")
_BROAD_QUALITY_SOURCE = Path("ledgers/build/broad-canonical-quality.v1.json")
_INDUSTRY_GATE_SOURCE = Path("experiments/aetf_industry_v07/reports/REBUILD_GATE.json")
_SOURCE_CUTOFF = date(2026, 8, 27)

_MARKET_FIELDS = (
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
    source_root = arguments.source_root.resolve()
    output_root = arguments.output_root.resolve()
    selection_path = arguments.selection.resolve()
    selection = json.loads(selection_path.read_text(encoding="utf-8"))
    identities = _selected_identities(source_root, selection)
    inventory = _source_inventory(source_root, selection_path)
    knowledge_cutoff_at = datetime.combine(_SOURCE_CUTOFF, time.max, tzinfo=UTC)

    raw = _load_curated_panel(source_root, identities, inventory)
    canonical = _build_canonical(raw, source_as_of_at=knowledge_cutoff_at)
    coverage_start = pd.Timestamp(canonical.index.get_level_values("session_date").min()).date()
    coverage_end = pd.Timestamp(canonical.index.get_level_values("session_date").max()).date()
    if coverage_end != _SOURCE_CUTOFF:
        raise ValueError("cn_etf_curated_history_does_not_reach_frozen_cutoff")
    calendar = _cn_calendar(coverage_start, coverage_end)

    data_contract = DataContractsCatalog.model_validate_json(
        arguments.contract.read_text(encoding="utf-8")
    )
    contract_by_key = {item.key: item.model_dump(mode="json") for item in data_contract.datasets}
    market_report, market_manifest = _publish_market_files(
        output_root,
        canonical,
        inventory=inventory,
        schema_fingerprint=sha256_hexdigest(contract_by_key["market_daily_bar"]),
    )
    calendar_report, calendar_manifest = _publish_calendar_files(
        output_root,
        calendar,
        schema_fingerprint=sha256_hexdigest(contract_by_key["calendar_session"]),
    )
    blockers = [
        *[item.reason_code for item in market_report.findings if item.severity == "blocker"],
        *[item.reason_code for item in calendar_report.findings if item.severity == "blocker"],
    ]
    blockers.extend(_source_gate_blockers(raw, selection, coverage_end=coverage_end))
    if blockers:
        report = {
            "status": "blocked_before_database_publication",
            "blockers": sorted(set(blockers)),
            "market_quality": _json_ready(asdict(market_report)),
            "calendar_quality": _json_ready(asdict(calendar_report)),
        }
        _write_json(output_root / "cn-etf-publication-blocked.v0.24.json", report)
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 2

    qualified_manifest, qualified_path, inventory_path = _qualified_import(
        output_root,
        inventory=inventory,
        row_count=len(canonical),
        knowledge_cutoff_at=knowledge_cutoff_at,
    )
    engine = create_postgres_engine(arguments.database_url)
    try:
        repository = V024BaselineRepository(engine)
        current = current_release_manifest()
        repository.register_dataset_definitions(
            data_contract,
            contract_release_sha256=current.contract_release.manifest_sha256,
            data_contract_sha256=current_contract_component_sha256("data_contracts"),
        )
        import_id = repository.record_qualified_import(
            qualified_manifest,
            payload_path=inventory_path,
        )
        _register_catalog(engine, identities, raw, inventory_fingerprint=inventory["fingerprint"])
        market_revision_id = repository.publish_dataset_revision(
            market_manifest,
            knowledge_cutoff_at=knowledge_cutoff_at,
            inputs=(
                RevisionInput(
                    input_kind="qualified_import_snapshot",
                    input_id=import_id,
                    input_fingerprint=qualified_manifest.content_hash,
                    role="curated_cn_etf_market_and_action_evidence",
                    ordinal=0,
                ),
            ),
        )
        calendar_revision_id = repository.publish_dataset_revision(
            calendar_manifest,
            knowledge_cutoff_at=knowledge_cutoff_at,
            inputs=(
                RevisionInput(
                    input_kind="qualified_import_snapshot",
                    input_id=import_id,
                    input_fingerprint=qualified_manifest.content_hash,
                    role="curated_cn_market_calendar_evidence",
                    ordinal=0,
                ),
            ),
        )
        market_assessment = _assessment(
            market_revision_id,
            "daily_ohlcv_research_backtest_v0.24",
            market_report,
            disclosure={
                "primary_source": "user_curated_akshare_sina",
                "price_semantics": "system_forward_cumulative_total_return_ohlc",
                "wind_validation_scope": "four_representative_categories_close_price_only",
                "yahoo_or_baostock_publication_input": False,
            },
        )
        calendar_assessment = _assessment(
            calendar_revision_id,
            "calendar_session_research_v0.24",
            calendar_report,
            disclosure={
                "calendar_source": "exchange_calendars_XSHG",
                "xshe_policy": "same_mainland_fund_sessions_as_xshg_for_selected_history",
            },
        )
        repository.record_dataset_assessment(market_assessment)
        repository.record_dataset_assessment(calendar_assessment)
        bindings = (
            ResearchAssetBinding(
                dataset_role="benchmark_market",
                data_category="daily_ohlcv_market_bar",
                dataset_key="market_daily_bar",
                dataset_revision_id=market_revision_id,
                quality_assessment_id=market_assessment.quality_assessment_id,
            ),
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
        )
        pools = []
        for pool_document in selection["pools"]:
            pools.append(
                _publish_pool(
                    repository,
                    engine,
                    pool_document,
                    identities=identities,
                    raw=raw,
                    calendar=calendar,
                    bindings=bindings,
                    import_id=import_id,
                    qualified_import_hash=qualified_manifest.content_hash,
                    knowledge_cutoff_at=knowledge_cutoff_at,
                    coverage_end=coverage_end,
                )
            )
        result = {
            "status": "cn_etf_research_baseline_active",
            "qualified_import_manifest": str(qualified_path),
            "market_revision_id": str(market_revision_id),
            "calendar_revision_id": str(calendar_revision_id),
            "canonical_row_count": len(canonical),
            "security_count": canonical["security_sid"].nunique(),
            "coverage_start": coverage_start.isoformat(),
            "coverage_end": coverage_end.isoformat(),
            "benchmark_security_key": "cn:xshg:510300",
            "pools": pools,
            "wind_validation_scope": "large/small-cap, growth and dividend close prices only",
        }
        _write_json(output_root / "cn-etf-publication-acceptance.v0.24.json", result)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    finally:
        engine.dispose()
    return 0


def _selected_identities(source_root: Path, selection: dict[str, Any]) -> pd.DataFrame:
    universe = json.loads((source_root / _UNIVERSE_SOURCE).read_text(encoding="utf-8"))
    requested = {
        (str(member["mic"]), str(member["code"]))
        for pool in selection["pools"]
        for member in pool["members"]
    }
    rows = [
        item
        for item in universe["assets"]
        if (str(item.get("mic")), str(item.get("local_code"))) in requested
    ]
    if len(rows) != len(requested):
        observed = {(str(item.get("mic")), str(item.get("local_code"))) for item in rows}
        raise ValueError(f"cn_etf_selection_identity_missing:{sorted(requested - observed)}")
    frame = pd.DataFrame(rows)
    if frame.duplicated(["mic", "local_code"]).any():
        raise ValueError("cn_etf_selection_identity_is_ambiguous")
    return frame


def _source_inventory(source_root: Path, selection_path: Path) -> dict[str, Any]:
    paths = [
        _STYLE_SOURCE,
        _INDUSTRY_SOURCE,
        _UNIVERSE_SOURCE,
        _BROAD_QUALITY_SOURCE,
    ]
    optional = source_root / _INDUSTRY_GATE_SOURCE
    if optional.is_file():
        paths.append(_INDUSTRY_GATE_SOURCE)
    files = [
        {
            "relative_path": path.as_posix(),
            "sha256": _file_hash(source_root / path),
            "byte_count": (source_root / path).stat().st_size,
        }
        for path in paths
    ]
    files.append(
        {
            "relative_path": "repository:evidence/v0.24/cn_etf_research_selection.v0.24.0.json",
            "sha256": _file_hash(selection_path),
            "byte_count": selection_path.stat().st_size,
        }
    )
    semantic = {
        "schema": "migratory_bird.cn_etf_curated_source_inventory.v0.24",
        "source_root_role": "user_curated_local_research_dataset",
        "frozen_cutoff": _SOURCE_CUTOFF,
        "files": files,
        "excluded_sources": ["yahoo_cn_etf_history", "baostock_limited_history_probe"],
        "wind_validation_scope": "representative_close_price_only_not_full_panel",
    }
    return {**semantic, "fingerprint": sha256_hexdigest(semantic)}


def _load_curated_panel(
    source_root: Path,
    identities: pd.DataFrame,
    inventory: dict[str, Any],
) -> pd.DataFrame:
    requested = set(identities["local_code"].astype(str))
    style = pd.read_parquet(source_root / _STYLE_SOURCE)
    style = style.loc[style["code"].astype(str).isin(requested)].copy()
    broad_quality = json.loads(
        (source_root / _BROAD_QUALITY_SOURCE).read_text(encoding="utf-8")
    )
    by_code = {
        str(item["local_code"]): item
        for item in broad_quality["assets"]
        if str(item.get("local_code")) in requested
    }
    style_codes = set(style["code"].astype(str))
    style_frames = []
    for code in sorted(style_codes):
        source = by_code[code]
        object_path = (
            source_root
            / "objects"
            / "sha256"
            / f"{source['adjustment_ref']['content_hash']}.parquet"
        )
        if _file_hash(object_path) != source["adjustment_ref"]["content_hash"]:
            raise ValueError(f"cn_etf_style_adjustment_object_hash_differs:{code}")
        frame = pd.read_parquet(object_path)
        frame["source_kind"] = "curated_broad_adjustment"
        frame["source_object_hash"] = source["adjustment_ref"]["content_hash"]
        frame = _restore_raw_from_hfq_candidate(frame).rename(
            columns={"local_code": "code"}
        )
        frame["tradable_open"] = frame["volume"].gt(0) & frame["amount"].gt(0)
        style_frames.append(frame)
    style = pd.concat(style_frames, ignore_index=True)

    industry = pd.read_parquet(source_root / _INDUSTRY_SOURCE)
    industry = industry.loc[industry["code"].astype(str).isin(requested)].copy()
    industry["source_kind"] = "official_oracle_corrected_industry"
    industry["source_object_hash"] = _file_hash(source_root / _INDUSTRY_SOURCE)
    identity = identities.set_index(["mic", "local_code"])
    frames = []
    for frame in (style, industry):
        frame["code"] = frame["code"].astype(str)
        frame["session_date"] = pd.to_datetime(frame["session_date"]).dt.normalize()
        frame = frame.loc[frame["session_date"] <= pd.Timestamp(_SOURCE_CUTOFF)].copy()
        if "price_scale" not in frame:
            raise ValueError("cn_etf_curated_panel_lacks_price_scale")
        for row in frame.itertuples(index=False):
            key = (str(row.mic), str(row.code))
            if key not in identity.index:
                continue
        frame["security_sid"] = [
            identity.at[(mic, code), "security_sid"]
            for mic, code in zip(frame["mic"], frame["code"], strict=True)
        ]
        frame["listing_sid"] = [
            identity.at[(mic, code), "listing_sid"]
            for mic, code in zip(frame["mic"], frame["code"], strict=True)
        ]
        frames.append(frame)
    combined = pd.concat(frames, ignore_index=True)
    if set(combined["code"].astype(str)) != requested:
        raise ValueError("cn_etf_curated_panel_does_not_cover_selection")
    if combined.duplicated(["listing_sid", "session_date"]).any():
        raise ValueError("cn_etf_curated_panel_has_duplicate_listing_sessions")
    combined.attrs["inventory_fingerprint"] = inventory["fingerprint"]
    return combined.sort_values(["listing_sid", "session_date"], kind="mergesort")


def _restore_raw_from_hfq_candidate(frame: pd.DataFrame) -> pd.DataFrame:
    """Undo the curated broad object's documented HFQ candidate coordinate."""

    rows = frame.copy()
    required = {
        "open",
        "high",
        "low",
        "close",
        "volume",
        "price_scale",
        "cash_offset",
    }
    if not required.issubset(rows.columns):
        raise ValueError("cn_etf_broad_adjustment_object_has_unknown_schema")
    scale = pd.to_numeric(rows["price_scale"], errors="raise")
    cash = pd.to_numeric(rows["cash_offset"], errors="raise")
    if (scale <= 0).any():
        raise ValueError("cn_etf_broad_adjustment_object_has_invalid_scale")
    for field in ("open", "high", "low", "close"):
        adjusted = pd.to_numeric(rows[field], errors="raise")
        rows[f"{field}_raw"] = (adjusted - cash) / scale
        reconstructed = rows[f"{field}_raw"] * scale + cash
        if not reconstructed.equals(adjusted):
            delta = (reconstructed - adjusted).abs().max()
            if delta > 1e-12:
                raise ValueError("cn_etf_broad_adjusted_price_cannot_be_inverted")
    rows["volume"] = pd.to_numeric(rows["volume"], errors="raise") * scale
    return rows.drop(columns=["open", "high", "low", "close"])


def _build_canonical(frame: pd.DataFrame, *, source_as_of_at: datetime) -> pd.DataFrame:
    rows = frame.copy()
    scale = pd.to_numeric(rows["price_scale"], errors="raise")
    if (scale <= 0).any():
        raise ValueError("cn_etf_curated_price_scale_is_invalid")
    for field in ("open", "high", "low", "close"):
        rows[f"{field}_provider_split_normalized"] = (
            pd.to_numeric(rows[f"{field}_raw"], errors="raise") * scale
        )
    rows["volume_provider_split_normalized"] = (
        pd.to_numeric(rows["volume"], errors="raise") / scale
    )
    rows["close_as_traded"] = pd.to_numeric(rows["close_raw"], errors="raise")
    rows["cash_offset"] = pd.to_numeric(rows["cash_offset"], errors="raise")
    rows["cash_dividend"] = rows.groupby("listing_sid", sort=True)["cash_offset"].diff()
    rows["cash_dividend"] = rows["cash_dividend"].fillna(rows["cash_offset"])
    if (rows["cash_dividend"] < -1e-12).any():
        raise ValueError("cn_etf_curated_cash_offset_is_not_monotonic")
    rows["cash_dividend"] = rows["cash_dividend"].clip(lower=0.0)
    prior_scale = rows.groupby("listing_sid", sort=True)["price_scale"].shift()
    ratio = rows["price_scale"] / prior_scale
    rows["split_ratio"] = ratio.where((ratio - 1.0).abs() > 1e-12, 0.0).fillna(0.0)
    rows["capital_gain_distribution"] = 0.0
    rows["currency"] = "CNY"
    rows["source_as_of_at"] = source_as_of_at
    fingerprint_fields = (
        "listing_sid",
        "security_sid",
        "session_date",
        "open_raw",
        "high_raw",
        "low_raw",
        "close_raw",
        "volume",
        "amount",
        "price_scale",
        "cash_offset",
        "source_kind",
        "source_object_hash",
    )
    rows["source_row_fingerprint"] = [
        hashlib.sha256("\x1f".join(map(str, values)).encode()).hexdigest()
        for values in rows[list(fingerprint_fields)].itertuples(index=False, name=None)
    ]
    panel = rows.set_index(["listing_sid", "session_date"]).sort_index()
    canonical = build_total_return_panel(panel)
    missing = set(_MARKET_FIELDS).difference(canonical.columns)
    if missing:
        raise ValueError(f"cn_etf_canonical_fields_missing:{sorted(missing)}")
    return canonical[list(_MARKET_FIELDS)]


def _cn_calendar(start: date, end: date) -> pd.DataFrame:
    calendar = xcals.get_calendar("XSHG", start=str(start), end=str(end + timedelta(days=1)))
    labels = calendar.sessions[
        (calendar.sessions >= pd.Timestamp(start)) & (calendar.sessions <= pd.Timestamp(end))
    ]
    rows = []
    for key in ("XSHG", "XSHE"):
        rows.extend(
            {
                "calendar_key": key,
                "session_date": label.date(),
                "open_at_utc": calendar.session_open(label).to_pydatetime().astimezone(UTC),
                "close_at_utc": calendar.session_close(label).to_pydatetime().astimezone(UTC),
            }
            for label in labels
        )
    return pd.DataFrame(rows).set_index(["calendar_key", "session_date"]).sort_index()


def _publish_market_files(
    output_root: Path,
    canonical: pd.DataFrame,
    *,
    inventory: dict[str, Any],
    schema_fingerprint: str,
) -> tuple[Any, Any]:
    manifest = publish_market_daily_revision(
        object_root=output_root / "objects",
        manifest_root=output_root / "manifests",
        dataset_key="market_daily_bar",
        frame=canonical,
        generation_fingerprint=sha256_hexdigest(
            {"implementation": "v0.24.cn_etf_curated_total_return.v1", "source": inventory}
        ),
        schema_fingerprint=schema_fingerprint,
        cleaning_version_fingerprint=sha256_hexdigest(
            {
                "price": "split_normalized_raw_plus_explicit_cash_distribution",
                "volume": "raw_volume_divided_by_split_scale",
                "total_return": "v0.24_multiplicative_system_coordinate",
            }
        ),
        source_identity_by_subject={
            str(listing_sid): (inventory["fingerprint"],)
            for listing_sid in canonical.index.get_level_values("listing_sid").unique()
        },
        maximum_subjects_per_bucket=16,
    )
    return assess_dataset_revision(manifest=manifest, frame=canonical.reset_index()), manifest


def _publish_calendar_files(
    output_root: Path,
    calendar: pd.DataFrame,
    *,
    schema_fingerprint: str,
) -> tuple[Any, Any]:
    version = importlib.metadata.version("exchange-calendars")
    generation = sha256_hexdigest(
        {
            "library": "exchange_calendars",
            "version": version,
            "source_calendar": "XSHG",
            "published_calendar_keys": ["XSHG", "XSHE"],
            "coverage": [
                str(calendar.index.get_level_values(1).min()),
                str(calendar.index.get_level_values(1).max()),
            ],
        }
    )
    manifest = publish_dataset_revision(
        object_root=output_root / "objects",
        manifest_root=output_root / "manifests",
        dataset_key="calendar_session",
        domain="calendar_session",
        subject_identity="calendar_key",
        time_axis="session_date",
        availability_axis=None,
        frame=calendar,
        generation_fingerprint=generation,
        schema_fingerprint=schema_fingerprint,
        cleaning_version_fingerprint=generation,
        source_identity_by_subject={"XSHG": (generation,), "XSHE": (generation,)},
        maximum_subjects_per_bucket=2,
    )
    return assess_dataset_revision(manifest=manifest, frame=calendar.reset_index()), manifest


def _source_gate_blockers(
    raw: pd.DataFrame,
    selection: dict[str, Any],
    *,
    coverage_end: date,
) -> list[str]:
    blockers = []
    expected = {
        str(member["code"])
        for pool in selection["pools"]
        for member in pool["members"]
    }
    if set(raw["code"].astype(str)) != expected:
        blockers.append("selected_asset_population_differs")
    if raw.duplicated(["listing_sid", "session_date"]).any():
        blockers.append("duplicate_listing_session")
    if raw[["open_raw", "high_raw", "low_raw", "close_raw"]].isna().any(axis=None):
        blockers.append("missing_ohlc")
    if (raw[["open_raw", "high_raw", "low_raw", "close_raw"]] <= 0).any(axis=None):
        blockers.append("nonpositive_ohlc")
    if (raw[["volume", "amount"]] < 0).any(axis=None):
        blockers.append("negative_volume_or_amount")
    last = raw.groupby("code")["session_date"].max().dt.date
    if any(value != coverage_end for value in last):
        blockers.append("selected_asset_does_not_reach_frozen_cutoff")
    return blockers


def _qualified_import(
    output_root: Path,
    *,
    inventory: dict[str, Any],
    row_count: int,
    knowledge_cutoff_at: datetime,
) -> tuple[QualifiedImportManifest, Path, Path]:
    inventory_path = output_root / "cn-etf-curated-source-inventory.v0.24.json"
    _write_json(inventory_path, inventory)
    manifest = QualifiedImportManifest(
        source_system_key="user_curated_akshare_sina_cn_etf",
        source_release_key="cn_etf_style9_plus_star1_and_industry6_2026_08_27",
        source_schema_fingerprint=sha256_hexdigest(
            {"style": "broad_adjustment_panel", "industry": "official_oracle_panel"}
        ),
        extraction_fingerprint=inventory["fingerprint"],
        extracted_at=knowledge_cutoff_at,
        knowledge_cutoff_at=knowledge_cutoff_at,
        media_type="application/json",
        byte_count=inventory_path.stat().st_size,
        row_count=row_count,
        object_uri=inventory_path.name,
        content_hash=_file_hash(inventory_path),
        reconciliation_document={
            "primary_history": "curated_akshare_sina",
            "official_identity": "sse_szse_inventory",
            "official_corporate_action_oracle": "industry6_rebuild",
            "wind_scope": "representative_close_price_only",
        },
        approval_document={
            "review_status": "approved",
            "reviewed_by": "dataset_owner",
            "provider_raw_claim": False,
            "provider_pit_claim": False,
            "known_limitations": [
                "Wind comparison covers only representative size growth and dividend closes",
                "daily official suspension and price-limit status is not a source field",
                "documented missing bars remain explicit and are never synthetically filled",
            ],
        },
    )
    manifest_path = output_root / "cn-etf-qualified-import.v0.24.json"
    _write_text(manifest_path, manifest.model_dump_json(indent=2) + "\n")
    return manifest, manifest_path, inventory_path


def _register_catalog(
    engine: Any,
    identities: pd.DataFrame,
    raw: pd.DataFrame,
    *,
    inventory_fingerprint: str,
) -> None:
    first_by_code = raw.groupby("code")["session_date"].min().dt.date
    with engine.begin() as connection:
        for row in identities.sort_values(["mic", "local_code"]).itertuples(index=False):
            code = str(row.local_code)
            security_sid = uuid.UUID(str(row.security_sid))
            listing_sid = uuid.UUID(str(row.listing_sid))
            security_key = f"cn:{str(row.mic).lower()}:{code}"
            security = connection.execute(
                select(_SECURITY).where(_SECURITY.c.security_sid == security_sid)
            ).mappings().one_or_none()
            expected_security = {
                "security_key": security_key,
                "name": code,
                "instrument_family": "etf",
                "status": "active",
            }
            if security is None:
                connection.execute(
                    insert(_SECURITY).values(security_sid=security_sid, **expected_security)
                )
            elif any(str(security[key]) != value for key, value in expected_security.items()):
                raise ValueError(f"cn_etf_security_identity_conflict:{code}")
            listing = connection.execute(
                select(_LISTING).where(_LISTING.c.listing_sid == listing_sid)
            ).mappings().one_or_none()
            expected_listing = {
                "security_sid": security_sid,
                "market_key": "CN",
                "venue_mic": str(row.mic),
                "currency": "CNY",
                "calendar_key": str(row.mic),
                "valid_from": first_by_code[code],
                "valid_to": None,
            }
            if listing is None:
                connection.execute(
                    insert(_LISTING).values(listing_sid=listing_sid, **expected_listing)
                )
            elif any(listing[key] != value for key, value in expected_listing.items()):
                raise ValueError(f"cn_etf_listing_identity_conflict:{code}")
            identifier_document = {
                "security_sid": security_sid,
                "listing_sid": listing_sid,
                "provider_key": "akshare_sina_curated",
                "identifier_type": "market_local_code",
                "identifier_value": f"{row.mic}:{code}",
                "valid_from": first_by_code[code],
                "valid_to": None,
                "evidence_fingerprint": sha256_hexdigest(
                    {"inventory": inventory_fingerprint, "mic": row.mic, "code": code}
                ),
            }
            identifier_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"MigratoryBird-v0.24:identifier:{sha256_hexdigest(identifier_document)}",
            )
            if connection.scalar(
                select(_IDENTIFIER.c.identifier_interval_id).where(
                    _IDENTIFIER.c.identifier_interval_id == identifier_id
                )
            ) is None:
                connection.execute(
                    insert(_IDENTIFIER).values(
                        identifier_interval_id=identifier_id,
                        **identifier_document,
                    )
                )
            acquisition_document = {
                "security_sid": security_sid,
                "listing_sid": listing_sid,
                "provider_key": "akshare_sina",
                "identifier_type": "acquisition_symbol_hint",
                "identifier_value": f"{'SH' if row.mic == 'XSHG' else 'SZ'}{code}",
                "valid_from": first_by_code[code],
                "valid_to": None,
                "evidence_fingerprint": sha256_hexdigest(
                    {
                        "inventory": inventory_fingerprint,
                        "provider": "akshare_sina",
                        "symbol": row.provider_symbol,
                    }
                ),
            }
            acquisition_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"MigratoryBird-v0.24:identifier:"
                f"{sha256_hexdigest(acquisition_document)}",
            )
            if connection.scalar(
                select(_IDENTIFIER.c.identifier_interval_id).where(
                    _IDENTIFIER.c.identifier_interval_id == acquisition_id
                )
            ) is None:
                connection.execute(
                    insert(_IDENTIFIER).values(
                        identifier_interval_id=acquisition_id,
                        **acquisition_document,
                    )
                )


def _publish_pool(
    repository: V024BaselineRepository,
    engine: Any,
    pool_document: dict[str, Any],
    *,
    identities: pd.DataFrame,
    raw: pd.DataFrame,
    calendar: pd.DataFrame,
    bindings: tuple[ResearchAssetBinding, ...],
    import_id: uuid.UUID,
    qualified_import_hash: str,
    knowledge_cutoff_at: datetime,
    coverage_end: date,
) -> dict[str, Any]:
    pool_key = str(pool_document["pool_key"])
    codes = tuple(str(item["code"]) for item in pool_document["members"])
    identity = identities.set_index("local_code")
    members = tuple(
        FixedMembershipRow(
            security_sid=uuid.UUID(str(identity.at[code, "security_sid"])),
            effective_from=pd.Timestamp(
                raw.loc[raw["code"].astype(str).eq(code), "session_date"].min()
            ).date(),
            effective_to=None,
            source_fingerprint=sha256_hexdigest(
                {"qualified_import_hash": qualified_import_hash, "pool": pool_key, "code": code}
            ),
        )
        for code in codes
    )
    membership = repository.publish_fixed_membership(
        universe_key=pool_key,
        methodology_document={
            "selection_role": "reviewed_research_pool_not_market_environment_contract",
            "selection_document": "evidence/v0.24/cn_etf_research_selection.v0.24.0.json",
            "members": list(codes),
            "time_local_entry": "first_supported_market_session_per_security",
            "provider_pit_claim": False,
            "full_lifetime_history_required": False,
        },
        members=members,
        knowledge_cutoff_at=knowledge_cutoff_at,
        coverage_end=coverage_end,
        qualified_import_snapshot_id=import_id,
    )
    states, state_disclosure = _asset_states(
        raw.loc[raw["code"].astype(str).isin(codes)].copy(),
        calendar,
    )
    activation_channel = f"research_{pool_key}"
    publication = repository.publish_research_asset_pool(
        universe_definition_id=membership.universe_definition_id,
        membership_revision_id=membership.membership_revision_id,
        bindings=bindings,
        asset_states=states,
        knowledge_cutoff_at=knowledge_cutoff_at,
        coverage_start=min(item.effective_from for item in states),
        coverage_end=coverage_end,
        disclosure_document={
            "result_grade": "research_grade_user_curated_cn_etf",
            "pool_display_name": pool_document["display_name"],
            "market_environment_resolution": "market_CN_plus_instrument_family_etf_only",
            "configuration_readiness_owner": "experiment_runtime",
            "benchmark": {
                "security_key": "cn:xshg:510300",
                "dataset_role": "benchmark_market",
                "return_semantics": "system_total_return_close_adj",
            },
            "missing_bar_policy": "explicit_nontradable_state_and_last_legal_close_valuation",
            "daily_limit_state": "derived_conservatively_from_curated_adjusted_open_return",
            "source_limitations": {
                "official_daily_status_field": False,
                "wind_scope": "representative_close_price_only",
            },
            "asset_state": state_disclosure,
        },
        activation_channel=activation_channel,
        quality_policy_key="reviewed_cn_etf_research_v0.24",
    )
    generation = _activate(
        repository,
        engine,
        publication.asset_pool_revision_id,
        activation_channel=activation_channel,
    )
    return {
        "pool_key": pool_key,
        "activation_channel": activation_channel,
        "asset_pool_revision_id": str(publication.asset_pool_revision_id),
        "membership_revision_id": str(membership.membership_revision_id),
        "member_count": len(codes),
        "asset_state_interval_count": len(states),
        "head_generation": generation,
        "state_disclosure": state_disclosure,
    }


def _asset_states(
    frame: pd.DataFrame,
    calendar: pd.DataFrame,
) -> tuple[tuple[ResearchAssetStateRow, ...], dict[str, Any]]:
    sessions = tuple(
        pd.Timestamp(value).date()
        for value in calendar.reset_index()
        .loc[lambda value: value["calendar_key"].eq("XSHG"), "session_date"]
    )
    states = []
    missing_count = frozen_count = directional_count = 0
    for code, local in frame.groupby("code", sort=True):
        local = local.sort_values("session_date", kind="mergesort").copy()
        by_date = {pd.Timestamp(row.session_date).date(): row for row in local.itertuples()}
        first = min(by_date)
        relevant = [session for session in sessions if session >= first]
        semantic_rows = []
        previous_adjusted_close: float | None = None
        for session in relevant:
            row = by_date.get(session)
            if row is None:
                semantic = (
                    False,
                    False,
                    "frozen_last_legal_close",
                    ("cn_missing_source_bar",),
                )
                missing_count += 1
            else:
                open_adjusted = (
                    float(row.open_raw) * float(row.price_scale) + float(row.cash_offset)
                )
                close_adjusted = (
                    float(row.close_raw) * float(row.price_scale) + float(row.cash_offset)
                )
                directional = _directional_limit_reason(
                    str(code),
                    session,
                    open_adjusted=open_adjusted,
                    previous_adjusted_close=previous_adjusted_close,
                )
                if not bool(row.tradable_open) or float(row.volume) <= 0 or float(row.amount) <= 0:
                    semantic = (
                        True,
                        False,
                        "frozen_last_legal_close",
                        ("cn_zero_turnover_or_suspension",),
                    )
                    frozen_count += 1
                else:
                    semantic = (
                        True,
                        True,
                        "system_total_return_close_available",
                        () if directional is None else (directional,),
                    )
                    directional_count += int(directional is not None)
                previous_adjusted_close = close_adjusted
            semantic_rows.append((session, semantic))
        run_start = semantic_rows[0][0]
        run_semantic = semantic_rows[0][1]
        for index in range(1, len(semantic_rows) + 1):
            changed = index == len(semantic_rows) or semantic_rows[index][1] != run_semantic
            if not changed:
                continue
            effective_to = (
                sessions[sessions.index(semantic_rows[index - 1][0]) + 1]
                if sessions.index(semantic_rows[index - 1][0]) + 1 < len(sessions)
                else sessions[-1] + timedelta(days=1)
            )
            states.append(
                ResearchAssetStateRow(
                    security_sid=uuid.UUID(str(local.iloc[0]["security_sid"])),
                    listing_sid=uuid.UUID(str(local.iloc[0]["listing_sid"])),
                    effective_from=run_start,
                    effective_to=effective_to,
                    has_usable_market_data=run_semantic[0],
                    is_tradable=run_semantic[1],
                    valuation_state=run_semantic[2],
                    reason_codes=run_semantic[3],
                )
            )
            if index < len(semantic_rows):
                run_start = semantic_rows[index][0]
                run_semantic = semantic_rows[index][1]
    return tuple(states), {
        "missing_session_state_count": missing_count,
        "zero_turnover_or_suspension_state_count": frozen_count,
        "directional_limit_open_state_count": directional_count,
        "temporary_unavailability_resets_factor_history": False,
    }


def _directional_limit_reason(
    code: str,
    session: date,
    *,
    open_adjusted: float,
    previous_adjusted_close: float | None,
) -> str | None:
    if previous_adjusted_close is None or previous_adjusted_close <= 0:
        return None
    limit = (
        0.20
        if code == "588000" or (code == "159915" and session >= date(2020, 8, 24))
        else 0.10
    )
    return_value = open_adjusted / previous_adjusted_close - 1.0
    tolerance = 0.0005 / previous_adjusted_close
    if return_value >= limit - tolerance:
        return "cn_price_limit_up_at_open"
    if return_value <= -limit + tolerance:
        return "cn_price_limit_down_at_open"
    return None


def _assessment(
    revision_id: uuid.UUID,
    policy_key: str,
    report: Any,
    *,
    disclosure: dict[str, Any],
) -> DatasetAssessment:
    fingerprint = sha256_hexdigest(
        {"policy_key": policy_key, "quality_report": asdict(report), "disclosure": disclosure}
    )
    return DatasetAssessment(
        quality_assessment_id=uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:dataset-assessment:{revision_id}:{fingerprint}",
        ),
        dataset_revision_id=revision_id,
        usage_profile="research_backtest",
        policy_key=policy_key,
        policy_fingerprint=fingerprint,
        admission_status="passed" if report.blocker_count == 0 else "blocked",
        blocker_count=report.blocker_count,
        finding_document={"revision_quality": _json_ready(asdict(report))},
        disclosure_document=disclosure,
        assessed_at=datetime.now(UTC),
    )


def _activate(
    repository: V024BaselineRepository,
    engine: Any,
    asset_pool_revision_id: uuid.UUID,
    *,
    activation_channel: str,
) -> int:
    with engine.connect() as connection:
        current = connection.execute(
            select(_HEAD).where(
                _HEAD.c.usage_profile == "research_backtest",
                _HEAD.c.activation_channel == activation_channel,
            )
        ).mappings().one_or_none()
    if current is not None and current["asset_pool_revision_id"] == asset_pool_revision_id:
        return int(current["generation"])
    return repository.compare_and_swap_asset_pool_head(
        usage_profile="research_backtest",
        activation_channel=activation_channel,
        asset_pool_revision_id=asset_pool_revision_id,
        expected_generation=None if current is None else int(current["generation"]),
    )


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_ready(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_ready(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_ready(item) for item in value]
    if isinstance(value, (date, datetime, uuid.UUID)):
        return value.isoformat() if hasattr(value, "isoformat") else str(value)
    return value


def _write_json(path: Path, document: dict[str, Any]) -> None:
    payload = json.dumps(
        _json_ready(document), ensure_ascii=False, sort_keys=True, indent=2
    )
    _write_text(path, payload + "\n")


def _write_text(path: Path, payload: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.read_text(encoding="utf-8") != payload:
        path.write_text(payload, encoding="utf-8")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument(
        "--source-root",
        type=Path,
        default=Path.home() / "QuantWork" / "HouniaoData" / "CN",
    )
    parser.add_argument(
        "--selection",
        type=Path,
        default=Path("evidence/v0.24/cn_etf_research_selection.v0.24.0.json"),
    )
    parser.add_argument(
        "--contract",
        type=Path,
        default=Path("v0.24/catalogs/data_contracts.v0.24.0.json"),
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("data/v024/canonical-research/cn-etf"),
    )
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
