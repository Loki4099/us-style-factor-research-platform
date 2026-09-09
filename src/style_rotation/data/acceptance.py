"""Formal, read-only acceptance for the v0.24 Asset Pool baseline."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import Engine, func, select, text

from style_rotation.config.current_release import (
    current_contract_component_sha256,
    validate_current_release_repository,
)
from style_rotation.data.asset_pool import AssetPoolProfile, AssetPoolService, ResolvedAssetPool
from style_rotation.persistence.database import database_status_from_engine
from style_rotation.persistence.v024_schema import V024_METADATA, v024_table_names

_HEAD = V024_METADATA.tables["data.asset_pool_head"]
_REVISION = V024_METADATA.tables["data.dataset_revision"]
_REVISION_INPUT = V024_METADATA.tables["data.dataset_revision_input"]
_DEFINITION = V024_METADATA.tables["data.dataset_definition"]
_CONTRACT_ATTESTATION = V024_METADATA.tables["data.dataset_contract_attestation"]
_SOURCE = V024_METADATA.tables["data.source_snapshot"]
_QUALIFIED_IMPORT = V024_METADATA.tables["data.qualified_import_snapshot"]
_MEMBERSHIP_REVISION = V024_METADATA.tables["data.membership_revision"]
_MEMBERSHIP_INTERVAL = V024_METADATA.tables["data.universe_membership_interval"]
_ARTIFACT_DEPENDENCY = V024_METADATA.tables["lineage.artifact_dependency"]

_EXPECTED_DATABASE_REVISION = "20260909_015_asset_information"
_DATA_CONTRACT_SHA256 = current_contract_component_sha256("data_contracts")
_EXPECTED_SCHEMAS = ("catalog", "data", "lineage", "product", "ops")
_BASE_BINDINGS = {
    "benchmark_market": ("daily_ohlcv_market_bar", "market_daily_bar"),
    "calendar": ("trading_calendar_session", "calendar_session"),
    "valuation_market": ("daily_ohlcv_market_bar", "market_daily_bar"),
}
_RESEARCH_BINDINGS = {
    **_BASE_BINDINGS,
    "equal_weight_benchmark": ("daily_ohlcv_market_bar", "market_daily_bar"),
    "treasury_3mo": ("rate_observation", "reference_rate_observation"),
}
_US_BINDINGS = _RESEARCH_BINDINGS
_TOTAL_RETURN_COLUMNS = {
    "security_sid",
    "currency",
    "open_provider_split_normalized",
    "high_provider_split_normalized",
    "low_provider_split_normalized",
    "close_provider_split_normalized",
    "close_as_traded",
    "volume_provider_split_normalized",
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
}
_FORBIDDEN_CANONICAL_PRICE_COLUMNS = {
    "adj_close",
    "adjusted_close",
    "provider_adjusted_close",
    "provider_adj_close",
}
_OHLC_GEOMETRY_ATOL = 1e-12
_OHLC_GEOMETRY_RTOL = 1e-12


@dataclass(frozen=True, slots=True)
class AssetPoolAcceptanceSpec:
    profile: AssetPoolProfile
    activation_channel: str
    universe_key: str
    membership_mode: str
    market_key: str
    instrument_family: str
    currency: str
    calendar_keys: tuple[str, ...]
    benchmark_security_key: str | None = None
    equal_weight_security_key: str | None = None


ASSET_POOL_ACCEPTANCE_SPECS = (
    AssetPoolAcceptanceSpec(
        profile="research_backtest",
        activation_channel="research_us_stock_sp500_historical",
        universe_key="sp500_historical_free_research",
        membership_mode="reconstructed",
        market_key="US",
        instrument_family="stock",
        currency="USD",
        calendar_keys=("XNYS",),
        benchmark_security_key="v024:spy",
        equal_weight_security_key="v024:rsp",
    ),
    AssetPoolAcceptanceSpec(
        profile="research_backtest",
        activation_channel="research_us_etf_exact20",
        universe_key="us_etf_exact20_research",
        membership_mode="fixed_research_selection",
        market_key="US",
        instrument_family="etf",
        currency="USD",
        calendar_keys=("XNYS",),
        benchmark_security_key="v024:spy",
        equal_weight_security_key="v024:rsp",
    ),
    AssetPoolAcceptanceSpec(
        profile="production_current",
        activation_channel="production_us_stock_sp500_current",
        universe_key="sp500_current_production",
        membership_mode="current_snapshot",
        market_key="US",
        instrument_family="stock",
        currency="USD",
        calendar_keys=("XNYS",),
        benchmark_security_key="v024:spy",
        equal_weight_security_key="v024:rsp",
    ),
    AssetPoolAcceptanceSpec(
        profile="production_current",
        activation_channel="production_us_etf_exact20",
        universe_key="us_etf_exact20_research",
        membership_mode="fixed_research_selection",
        market_key="US",
        instrument_family="etf",
        currency="USD",
        calendar_keys=("XNYS",),
        benchmark_security_key="v024:spy",
        equal_weight_security_key="v024:rsp",
    ),
    AssetPoolAcceptanceSpec(
        profile="research_backtest",
        activation_channel="research_cn_etf_style9_plus_star1",
        universe_key="cn_etf_style9_plus_star1",
        membership_mode="fixed_research_selection",
        market_key="CN",
        instrument_family="etf",
        currency="CNY",
        calendar_keys=("XSHE", "XSHG"),
        benchmark_security_key="cn:xshg:510300",
    ),
    AssetPoolAcceptanceSpec(
        profile="research_backtest",
        activation_channel="research_cn_etf_industry6",
        universe_key="cn_etf_industry6",
        membership_mode="fixed_research_selection",
        market_key="CN",
        instrument_family="etf",
        currency="CNY",
        calendar_keys=("XSHE", "XSHG"),
        benchmark_security_key="cn:xshg:510300",
    ),
    AssetPoolAcceptanceSpec(
        profile="production_current",
        activation_channel="production_cn_etf_style9_plus_star1",
        universe_key="cn_etf_style9_plus_star1",
        membership_mode="fixed_research_selection",
        market_key="CN",
        instrument_family="etf",
        currency="CNY",
        calendar_keys=("XSHE", "XSHG"),
        benchmark_security_key="cn:xshg:510300",
    ),
    AssetPoolAcceptanceSpec(
        profile="production_current",
        activation_channel="production_cn_etf_industry6",
        universe_key="cn_etf_industry6",
        membership_mode="fixed_research_selection",
        market_key="CN",
        instrument_family="etf",
        currency="CNY",
        calendar_keys=("XSHE", "XSHG"),
        benchmark_security_key="cn:xshg:510300",
    ),
)


def accept_v024_asset_pools(
    engine: Engine,
    *,
    database_url: str,
    project_root: Path,
    data_root: Path,
    accepted_at: datetime | None = None,
) -> dict[str, Any]:
    """Fail closed unless all current Asset Pool heads are self-contained."""

    timestamp = accepted_at or datetime.now(UTC)
    if timestamp.tzinfo is None:
        raise ValueError("Asset Pool acceptance time must be timezone-aware")
    release = validate_current_release_repository(project_root)
    status = database_status_from_engine(engine, database_url)
    _require(status.database_name.endswith("_v024"), "acceptance targets a non-v0.24 database")
    _require(
        status.current_revision == _EXPECTED_DATABASE_REVISION,
        "database is not at the v0.24 baseline revision",
    )
    _require(
        status.head_revisions == (_EXPECTED_DATABASE_REVISION,),
        "migration source does not expose one v0.24 head",
    )
    _require(status.present_schemas == _EXPECTED_SCHEMAS, "database schema set differs")
    _require(not status.missing_schemas, "database is missing required v0.24 schemas")
    _validate_physical_schema(engine)

    service = AssetPoolService(engine)
    expected_heads = {
        (item.profile, item.activation_channel) for item in ASSET_POOL_ACCEPTANCE_SPECS
    }
    with engine.connect() as connection:
        observed_heads = {
            (str(row.usage_profile), str(row.activation_channel))
            for row in connection.execute(select(_HEAD.c.usage_profile, _HEAD.c.activation_channel))
        }
    _require(observed_heads == expected_heads, "active Asset Pool head set differs")

    verified_revision_fingerprints: set[str] = set()
    pool_reports: list[dict[str, Any]] = []
    for spec in ASSET_POOL_ACCEPTANCE_SPECS:
        pool = service.resolve(
            profile=spec.profile,
            activation_channel=spec.activation_channel,
        )
        _validate_pool_identity(pool, spec)
        _validate_pinned_resolution(service, pool)
        valuation = service.load_dataset(
            pool,
            role="valuation_market",
            data_root=data_root,
        )
        verified_revision_fingerprints.add(pool.binding("valuation_market").revision_fingerprint)
        lineage = _validate_bindings_and_lineage(
            engine,
            service=service,
            pool=pool,
            spec=spec,
            data_root=data_root,
            verified_revision_fingerprints=verified_revision_fingerprints,
        )
        valuation_summary = validate_population_market_frame(pool, valuation)
        membership_summary = _validate_membership(engine, pool)
        pool_reports.append(
            {
                "profile": pool.profile,
                "activation_channel": pool.activation_channel,
                "head_generation": pool.head_generation,
                "asset_pool_revision_id": str(pool.asset_pool_revision_id),
                "release_fingerprint": pool.release_fingerprint,
                "universe_key": pool.universe_key,
                "membership_mode": pool.membership_mode,
                "membership_revision_id": str(pool.membership_revision_id),
                "coverage_start": pool.coverage_start.isoformat(),
                "coverage_end": pool.coverage_end.isoformat(),
                "knowledge_cutoff_at": pool.knowledge_cutoff_at.isoformat(),
                "available_security_count": len(pool.available_security_sids),
                "blocked_security_count": len(pool.blocked_security_sids),
                "asset_state_row_count": len(pool.asset_states),
                "membership": membership_summary,
                "valuation": valuation_summary,
                "bindings": lineage,
            }
        )
    _validate_profile_isolation(service)
    return {
        "schema_version": "v0.24.asset_pool_acceptance.v1",
        "status": "passed",
        "accepted_at": timestamp.isoformat(),
        "release_key": release.release_key,
        "contract_version": release.contract_version,
        "database": status.to_dict(),
        "assertions": {
            "authoritative_contract_release": "passed",
            "single_v0.24_database_baseline": "passed",
            "exact_active_head_set": "passed",
            "profile_isolation": "passed",
            "exact_revision_lineage_and_payload_hashes": "passed",
            "objective_asset_state_boundary": "passed",
            "system_total_return_coordinate": "passed",
            "hard_coded_inventory_counts": "not_used",
        },
        "pools": pool_reports,
    }


def write_acceptance_report(report: dict[str, Any], path: Path) -> None:
    """Atomically publish evidence only after every acceptance assertion passed."""

    if report.get("status") != "passed":
        raise ValueError("only a passing Asset Pool acceptance report can be published")
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    handle, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()


def validate_population_market_frame(
    pool: ResolvedAssetPool,
    frame: pd.DataFrame,
) -> dict[str, Any]:
    """Validate the exact downstream-facing OHLCV population after Asset state."""

    _require(not frame.empty, "population valuation Dataset is empty")
    missing = _TOTAL_RETURN_COLUMNS - set(frame.columns)
    _require(not missing, f"valuation Dataset lacks canonical columns: {sorted(missing)}")
    forbidden = _FORBIDDEN_CANONICAL_PRICE_COLUMNS.intersection(frame.columns)
    _require(not forbidden, f"provider adjusted price leaked into canonical output: {forbidden}")
    _require(
        {"listing_sid", "session_date"}.issubset(frame.columns),
        "valuation Dataset lacks its listing/session identity",
    )
    _require(
        not frame.duplicated(["listing_sid", "session_date"]).any(),
        "valuation Dataset has duplicate listing/session rows",
    )
    security_ids = frozenset(frame["security_sid"].astype(str))
    available_ids = frozenset(str(value) for value in pool.available_security_sids)
    _require(security_ids == available_ids, "available Securities and loaded valuation rows differ")
    sessions = pd.to_datetime(frame["session_date"], errors="raise").dt.date
    first_session = min(sessions)
    last_session = max(sessions)
    _require(
        pool.coverage_start <= first_session <= last_session <= pool.coverage_end,
        "population valuation coverage escapes the Asset Pool release",
    )
    numeric = frame[
        [
            "open_adj",
            "high_adj",
            "low_adj",
            "close_adj",
            "total_return_index",
            "adjustment_factor",
        ]
    ].to_numpy(dtype=float)
    _require(np.isfinite(numeric).all(), "canonical total-return coordinate is non-finite")
    _require((numeric > 0).all(), "canonical total-return coordinate is non-positive")
    expected_high = frame[["open_adj", "close_adj", "low_adj"]].max(axis=1)
    high_valid = (frame["high_adj"] >= expected_high) | np.isclose(
        frame["high_adj"],
        expected_high,
        rtol=_OHLC_GEOMETRY_RTOL,
        atol=_OHLC_GEOMETRY_ATOL,
    )
    _require(high_valid.all(), "canonical adjusted high violates OHLC geometry")
    expected_low = frame[["open_adj", "close_adj", "high_adj"]].min(axis=1)
    low_valid = (frame["low_adj"] <= expected_low) | np.isclose(
        frame["low_adj"],
        expected_low,
        rtol=_OHLC_GEOMETRY_RTOL,
        atol=_OHLC_GEOMETRY_ATOL,
    )
    _require(low_valid.all(), "canonical adjusted low violates OHLC geometry")
    return {
        "row_count": len(frame),
        "security_count": len(security_ids),
        "first_session": first_session.isoformat(),
        "last_session": last_session.isoformat(),
        "identity_unique": True,
        "canonical_total_return_coordinate": True,
        "ohlc_geometry_absolute_tolerance": _OHLC_GEOMETRY_ATOL,
        "ohlc_geometry_relative_tolerance": _OHLC_GEOMETRY_RTOL,
    }


def _validate_physical_schema(engine: Engine) -> None:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT table_schema,table_name FROM information_schema.tables "
                "WHERE table_schema IN ('catalog','data','lineage','ops','product') "
                "AND table_type='BASE TABLE'"
            )
        )
        observed = {f"{row.table_schema}.{row.table_name}" for row in rows}
    expected = set(v024_table_names())
    _require(observed == expected, "physical table set differs from the v0.24 baseline")
    _require(
        not any("v022" in name or "v023" in name for name in observed),
        "legacy-version table leaked into the v0.24 database",
    )


def _validate_pool_identity(pool: ResolvedAssetPool, spec: AssetPoolAcceptanceSpec) -> None:
    _require(pool.head_generation is not None and pool.head_generation >= 1, "head is unversioned")
    _require(pool.universe_key == spec.universe_key, "Asset Pool universe differs")
    _require(pool.membership_mode == spec.membership_mode, "membership semantics differ")
    _require(pool.coverage_start <= pool.coverage_end, "Asset Pool coverage is reversed")
    _require(pool.available_security_sids, "Asset Pool has no available Securities")
    scope = pool.runtime_scope()
    _require(
        scope.market_keys == (spec.market_key,)
        and scope.instrument_families == (spec.instrument_family,)
        and scope.currencies == (spec.currency,)
        and scope.calendar_keys == spec.calendar_keys,
        "Asset Pool runtime scope differs from its release acceptance specification",
    )
    _require(
        all(item.venue_mic.strip() and item.security_key.strip() for item in pool.asset_states),
        "Asset Pool contains unresolved identity or venue evidence",
    )


def _validate_pinned_resolution(service: AssetPoolService, pool: ResolvedAssetPool) -> None:
    pinned = service.resolve(
        profile=pool.profile,
        activation_channel=pool.activation_channel,
        asset_pool_revision_id=pool.asset_pool_revision_id,
    )
    _require(pinned.head_generation is None, "pinned resolution unexpectedly exposes head state")
    _require(pinned.release_fingerprint == pool.release_fingerprint, "pinned release differs")


def _validate_bindings_and_lineage(
    engine: Engine,
    *,
    service: AssetPoolService,
    pool: ResolvedAssetPool,
    spec: AssetPoolAcceptanceSpec,
    data_root: Path,
    verified_revision_fingerprints: set[str],
) -> list[dict[str, Any]]:
    bindings = {item.dataset_role: item for item in pool.bindings}
    expected_bindings = (
        _US_BINDINGS
        if pool.runtime_scope().market_keys == ("US",)
        else _BASE_BINDINGS
    )
    _require(set(bindings) == set(expected_bindings), "Asset Pool binding roles differ")
    result: list[dict[str, Any]] = []
    for role in sorted(bindings):
        binding = bindings[role]
        expected_category, expected_key = expected_bindings[role]
        _require(
            (binding.data_category, binding.dataset_key) == (expected_category, expected_key),
            f"{role} binding differs from the current daily-data contract",
        )
        revision, input_summary = _validate_revision_database_lineage(engine, pool, role)
        resolved_role_row_count: int | None = None
        if binding.revision_fingerprint not in verified_revision_fingerprints:
            try:
                raw = service.load_dataset(
                    pool,
                    role=role,
                    data_root=data_root,
                    enforce_asset_state=False,
                    reference_security_key=(
                        spec.benchmark_security_key
                        if role == "benchmark_market"
                        else (
                            spec.equal_weight_security_key
                            if role == "equal_weight_benchmark"
                            else None
                        )
                    ),
                )
            except LookupError as error:
                raise ValueError(
                    "v0.24_asset_pool_acceptance_failed: Dataset payload cannot be "
                    f"resolved:{pool.activation_channel}:{role}"
                ) from error
            resolved_role_row_count = len(raw)
            if role in {"benchmark_market", "equal_weight_benchmark"}:
                _require(
                    0 < len(raw) <= int(revision["row_count"]),
                    "resolved reference projection is empty or exceeds its revision",
                )
                _require(
                    raw["security_sid"].astype(str).nunique() == 1,
                    "resolved reference role does not contain exactly one Security:"
                    f"{pool.activation_channel}:{role}",
                )
            else:
                _require(
                    len(raw) == int(revision["row_count"]),
                    "resolved revision row count differs",
                )
            verified_revision_fingerprints.add(binding.revision_fingerprint)
        result.append(
            {
                "dataset_role": role,
                "data_category": binding.data_category,
                "dataset_key": binding.dataset_key,
                "dataset_revision_id": str(binding.dataset_revision_id),
                "revision_fingerprint": binding.revision_fingerprint,
                "coverage_start": binding.coverage_start.isoformat(),
                "coverage_end": binding.coverage_end.isoformat(),
                "row_count": int(revision["row_count"]),
                "resolved_role_row_count": resolved_role_row_count,
                "lineage_inputs": input_summary,
                "payload_hash_verification": "passed",
            }
        )
    return result


def _validate_revision_database_lineage(
    engine: Engine,
    pool: ResolvedAssetPool,
    role: str,
) -> tuple[dict[str, Any], dict[str, int]]:
    binding = pool.binding(role)
    with engine.connect() as connection:
        revision = (
            connection.execute(
                select(
                    _REVISION,
                    _DEFINITION.c.data_category,
                    _DEFINITION.c.definition_fingerprint,
                    _CONTRACT_ATTESTATION.c.dataset_definition_fingerprint,
                    _CONTRACT_ATTESTATION.c.data_contract_sha256,
                )
                .join(_DEFINITION, _DEFINITION.c.dataset_key == _REVISION.c.dataset_key)
                .join(
                    _CONTRACT_ATTESTATION,
                    (_CONTRACT_ATTESTATION.c.dataset_key == _DEFINITION.c.dataset_key)
                    & (_CONTRACT_ATTESTATION.c.data_contract_sha256 == _DATA_CONTRACT_SHA256),
                )
                .where(_REVISION.c.dataset_revision_id == binding.dataset_revision_id)
            )
            .mappings()
            .one()
        )
        inputs = tuple(
            connection.execute(
                select(_REVISION_INPUT).where(
                    _REVISION_INPUT.c.dataset_revision_id == binding.dataset_revision_id
                )
            ).mappings()
        )
        _require(inputs, "bound Dataset revision has no lineage inputs")
        counts: dict[str, int] = {}
        for item in inputs:
            kind = str(item["input_kind"])
            counts[kind] = counts.get(kind, 0) + 1
            if kind == "source_snapshot":
                fingerprint = connection.scalar(
                    select(_SOURCE.c.content_hash).where(_SOURCE.c.snapshot_id == item["input_id"])
                )
            elif kind == "qualified_import_snapshot":
                fingerprint = connection.scalar(
                    select(_QUALIFIED_IMPORT.c.content_hash).where(
                        _QUALIFIED_IMPORT.c.import_snapshot_id == item["input_id"]
                    )
                )
            elif kind == "dataset_revision":
                fingerprint = connection.scalar(
                    select(_REVISION.c.revision_fingerprint).where(
                        _REVISION.c.dataset_revision_id == item["input_id"]
                    )
                )
            else:  # pragma: no cover - constrained by PostgreSQL, kept fail-closed
                raise ValueError(f"unsupported Dataset lineage input kind: {kind}")
            _require(fingerprint == item["input_fingerprint"], "lineage input hash differs")
    _require(revision["data_category"] == binding.data_category, "binding category differs")
    _require(revision["dataset_key"] == binding.dataset_key, "binding Dataset key differs")
    _require(
        revision["revision_fingerprint"] == binding.revision_fingerprint,
        "binding revision fingerprint differs",
    )
    _require(
        revision["data_contract_sha256"] == _DATA_CONTRACT_SHA256
        and revision["definition_fingerprint"] == revision["dataset_definition_fingerprint"],
        "Dataset definition lacks current component-level contract conformance",
    )
    return dict(revision), dict(sorted(counts.items()))


def _validate_membership(engine: Engine, pool: ResolvedAssetPool) -> dict[str, Any]:
    with engine.connect() as connection:
        revision = (
            connection.execute(
                select(_MEMBERSHIP_REVISION).where(
                    _MEMBERSHIP_REVISION.c.membership_revision_id == pool.membership_revision_id
                )
            )
            .mappings()
            .one()
        )
        interval_count = int(
            connection.scalar(
                select(func.count())
                .select_from(_MEMBERSHIP_INTERVAL)
                .where(_MEMBERSHIP_INTERVAL.c.membership_revision_id == pool.membership_revision_id)
            )
            or 0
        )
        member_count = int(
            connection.scalar(
                select(func.count(func.distinct(_MEMBERSHIP_INTERVAL.c.security_sid)))
                .select_from(_MEMBERSHIP_INTERVAL)
                .where(_MEMBERSHIP_INTERVAL.c.membership_revision_id == pool.membership_revision_id)
            )
            or 0
        )
        source_count = int(
            connection.scalar(
                select(func.count())
                .select_from(_ARTIFACT_DEPENDENCY)
                .where(_ARTIFACT_DEPENDENCY.c.artifact_id == revision["artifact_id"])
            )
            or 0
        )
    _require(interval_count > 0 and member_count > 0, "membership revision is empty")
    asset_state_ids = {item.security_sid for item in pool.asset_states}
    _require(
        len(asset_state_ids) <= member_count,
        "asset state contains more Securities than the bound membership revision",
    )
    if pool.membership_mode == "current_snapshot":
        _require(len(asset_state_ids) == member_count, "current membership is not fully classified")
        _require(source_count == 3, "current S&P 500 membership lacks its three source bindings")
    return {
        "interval_count": interval_count,
        "security_count": member_count,
        "source_artifact_count": source_count,
        "content_fingerprint": str(revision["content_fingerprint"]),
    }


def _validate_profile_isolation(service: AssetPoolService) -> None:
    for spec in ASSET_POOL_ACCEPTANCE_SPECS:
        wrong_profile: AssetPoolProfile = (
            "production_current" if spec.profile == "research_backtest" else "research_backtest"
        )
        try:
            service.resolve(
                profile=wrong_profile,
                activation_channel=spec.activation_channel,
            )
        except LookupError:
            continue
        raise ValueError(
            f"cross-profile Asset Pool resolution was admitted: {spec.activation_channel}"
        )


def _require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(f"v0.24_asset_pool_acceptance_failed: {message}")
