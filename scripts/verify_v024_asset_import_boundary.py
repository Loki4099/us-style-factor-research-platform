"""Verify that external adjusted daily bars fit the v0.24 Asset runtime boundary.

This is deliberately an import-boundary diagnostic, not a shortcut around the
normal Dataset publication and quality gate.  It proves identity, market,
instrument-family and adjusted-bar compatibility before an external dataset is
published into a v0.24 Asset Pool.
"""

from __future__ import annotations

import argparse
import json
import re
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolAssetState, ResolvedAssetPool
from style_rotation.experiment.market_environment import (
    MarketExecutionEnvironmentError,
    resolve_market_execution_environment,
)
from style_rotation.factor.library_catalog import load_factor_registry

_REQUIRED_COLUMNS = {
    "market_key",
    "mic",
    "security_sid",
    "listing_sid",
    "session_date",
    "open",
    "high",
    "low",
    "close",
    "volume",
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--market-key", required=True)
    parser.add_argument("--instrument-family", required=True)
    parser.add_argument("--currency", required=True)
    parser.add_argument(
        "--calendar",
        action="append",
        default=[],
        metavar="MIC=CALENDAR_KEY",
        help="repeat once for every venue present in the candidate",
    )
    parser.add_argument("paths", nargs="+", type=Path)
    arguments = parser.parse_args()
    calendars = _calendar_mapping(tuple(arguments.calendar))
    report = verify_candidate(
        paths=tuple(arguments.paths),
        market_key=arguments.market_key,
        instrument_family=arguments.instrument_family,
        currency=arguments.currency,
        calendar_by_mic=calendars,
    )
    print(json.dumps(report, indent=2, sort_keys=True))


def verify_candidate(
    *,
    paths: tuple[Path, ...],
    market_key: str,
    instrument_family: str,
    currency: str,
    calendar_by_mic: dict[str, str],
) -> dict[str, object]:
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,31}", market_key):
        raise ValueError("candidate market_key is not canonical")
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", instrument_family):
        raise ValueError("candidate instrument_family is not canonical")
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValueError("candidate currency is not canonical")
    if not paths:
        raise ValueError("candidate has no Parquet paths")
    frames = []
    for path in paths:
        frame = pd.read_parquet(path)
        missing = sorted(_REQUIRED_COLUMNS - set(frame.columns))
        if missing:
            raise ValueError(f"candidate adjusted daily bar fields are missing:{missing}")
        frames.append(frame.loc[:, sorted(_REQUIRED_COLUMNS)].copy())
    candidate = pd.concat(frames, ignore_index=True)
    if candidate.empty:
        raise ValueError("candidate adjusted daily bars are empty")
    observed_markets = set(candidate["market_key"].astype(str))
    if observed_markets != {market_key}:
        raise ValueError(f"candidate market scope differs:{sorted(observed_markets)}")
    observed_mics = set(candidate["mic"].astype(str))
    if observed_mics != set(calendar_by_mic):
        raise ValueError("candidate venue/calendar mapping is incomplete or unused")
    for column in ("security_sid", "listing_sid"):
        try:
            candidate[column] = candidate[column].map(lambda value: str(uuid.UUID(str(value))))
        except ValueError as error:
            raise ValueError(f"candidate {column} contains an invalid UUID") from error
    dates = pd.to_datetime(candidate["session_date"], errors="raise")
    if dates.dt.tz is not None or dates.isna().any() or not dates.equals(dates.dt.normalize()):
        raise ValueError("candidate session_date is not a timezone-naive date")
    candidate["session_date"] = dates
    if candidate.duplicated(["listing_sid", "session_date"]).any():
        raise ValueError("candidate contains duplicate Listing/session rows")
    if candidate.groupby("listing_sid")["security_sid"].nunique().max() != 1:
        raise ValueError("candidate Listing maps to multiple Securities")
    if candidate.groupby("listing_sid")["mic"].nunique().max() != 1:
        raise ValueError("candidate Listing maps to multiple venues")
    numeric = candidate[["open", "high", "low", "close", "volume"]].apply(
        pd.to_numeric, errors="coerce"
    )
    if numeric.isna().any(axis=None) or not np.isfinite(numeric.to_numpy()).all():
        raise ValueError("candidate contains missing or nonfinite daily values")
    if (numeric[["open", "high", "low", "close"]] <= 0).any(axis=None):
        raise ValueError("candidate contains nonpositive adjusted prices")
    if (numeric["volume"] < 0).any():
        raise ValueError("candidate contains negative adjusted volume")
    scale = numeric[["open", "high", "low", "close"]].abs().max(axis=1).clip(lower=1.0)
    tolerance = scale * 1e-12
    if (
        (
            numeric["high"] + tolerance
            < numeric[["open", "close", "low"]].max(axis=1)
        )
        | (
            numeric["low"] - tolerance
            > numeric[["open", "close", "high"]].min(axis=1)
        )
    ).any():
        raise ValueError("candidate adjusted OHLC geometry is invalid")

    states = tuple(
        AssetPoolAssetState(
            security_sid=uuid.UUID(str(row.security_sid)),
            listing_sid=uuid.UUID(str(row.listing_sid)),
            security_key=f"candidate:{market_key.lower()}:{row.security_sid}",
            name=f"Candidate {row.security_sid}",
            market_key=market_key,
            instrument_family=instrument_family,
            venue_mic=str(row.mic),
            currency=currency,
            calendar_key=calendar_by_mic[str(row.mic)],
            effective_from=pd.Timestamp(row.first_session).date(),
            effective_to=None,
            observed_at=None,
            data_admitted=True,
            reason_codes=(),
        )
        for row in (
            candidate.groupby(["security_sid", "listing_sid", "mic"], as_index=False)
            .agg(first_session=("session_date", "min"))
            .itertuples(index=False)
        )
    )
    pool = _diagnostic_pool(states)
    scope = pool.runtime_scope()
    execution_environment_key: str | None
    execution_environment_error: str | None
    try:
        execution_environment = resolve_market_execution_environment(scope)
    except MarketExecutionEnvironmentError as error:
        execution_environment_key = None
        execution_environment_error = str(error)
    else:
        execution_environment_key = execution_environment.environment_key
        execution_environment_error = None
    factors = load_factor_registry()
    methods = current_research_method_registry()
    compatible_factors = tuple(
        item.definition_id
        for item in factors.definitions
        if instrument_family in item.applicable_asset_types
    )
    compatible_strategies = tuple(
        item.variant_key
        for item in methods.strategies
        if instrument_family in item.applicable_instrument_families
    )
    return {
        "status": "asset_import_boundary_passed",
        "runtime_scope": {
            "market_keys": scope.market_keys,
            "instrument_families": scope.instrument_families,
            "currencies": scope.currencies,
            "calendar_keys": scope.calendar_keys,
        },
        "row_count": len(candidate),
        "security_count": candidate["security_sid"].nunique(),
        "listing_count": candidate["listing_sid"].nunique(),
        "coverage_start": candidate["session_date"].min().date().isoformat(),
        "coverage_end": candidate["session_date"].max().date().isoformat(),
        "framework_compatibility": {
            "compatible_factor_definition_count": len(compatible_factors),
            "model_method_count_without_market_restriction": len(methods.models),
            "compatible_strategy_variants": compatible_strategies,
        },
        "market_execution_environment": {
            "registered_environment_key": execution_environment_key,
            "blocking_reason": execution_environment_error,
        },
        "full_experiment_ready": False,
        "remaining_admission_steps": (
            "publish_exact_v024_dataset_and_asset_pool_revisions",
            "validate_market_specific_execution_environment",
        ),
    }


def _calendar_mapping(values: tuple[str, ...]) -> dict[str, str]:
    result: dict[str, str] = {}
    for value in values:
        mic, separator, calendar_key = value.partition("=")
        if not separator or not mic.strip() or not calendar_key.strip():
            raise ValueError("calendar mapping must use MIC=CALENDAR_KEY")
        if mic in result:
            raise ValueError(f"duplicate candidate calendar mapping:{mic}")
        result[mic] = calendar_key
    if not result:
        raise ValueError("candidate requires at least one venue/calendar mapping")
    return result


def _diagnostic_pool(states: tuple[AssetPoolAssetState, ...]) -> ResolvedAssetPool:
    identity = sha256_hexdigest(
        tuple((item.security_sid, item.listing_sid) for item in states)
    )
    pool_id = uuid.uuid5(uuid.NAMESPACE_URL, f"v024:asset-import-diagnostic:{identity}")
    first = min(item.effective_from for item in states if item.effective_from is not None)
    return ResolvedAssetPool(
        asset_pool_revision_id=pool_id,
        profile="research_backtest",
        activation_channel="diagnostic_external_candidate",
        head_generation=None,
        universe_definition_id=uuid.uuid5(pool_id, "universe"),
        universe_key="diagnostic_external_candidate",
        membership_mode="external_candidate_not_activated",
        membership_revision_id=uuid.uuid5(pool_id, "membership"),
        data_binding_set_id=uuid.uuid5(pool_id, "bindings"),
        quality_gate_id=uuid.uuid5(pool_id, "quality"),
        knowledge_cutoff_at=datetime.now(UTC),
        coverage_start=first,
        coverage_end=date.today(),
        release_fingerprint=identity,
        bindings=(),
        asset_states=states,
    )


if __name__ == "__main__":
    main()
