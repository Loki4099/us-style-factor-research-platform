"""Export the accepted legacy history as reviewed v0.24 migration evidence.

This command is deliberately read-only against the source database.  It does
not publish a canonical ``market_daily_bar`` revision: legacy provider-adjusted
prices cannot be relabelled as the transparent v0.24 total-return coordinate.
Instead it writes identity, provider-normalized OHLCV evidence, membership
events, corporate actions, source identifiers, and lifecycle evidence as
content-addressed Parquet partitions.  The asset cleaning pipeline can then
verify those inputs and publish the canonical revision without re-querying the
legacy runtime tables.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import Connection, create_engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.baseline import QualifiedImportManifest, V024BaselineRepository
from style_rotation.persistence.session import create_postgres_engine

SCHEMA_VERSION = "v0.24.qualified_history_export.v2"
DEFAULT_DATASET_ID = "645c410d-4657-5956-b0b2-d9bbb5d0e460"
DEFAULT_LEDGER_ID = "4147449d-95f3-5e56-aa5f-fef6fde5fea0"

DATASET_ASSET_QUERY = """
SELECT DISTINCT asset_id::text AS legacy_asset_id
FROM data.v023_resolved_daily_bar
WHERE dataset_publication_id = :dataset_id
ORDER BY asset_id::text
"""

IDENTITY_QUERY = """
WITH dataset_assets AS (
  SELECT DISTINCT asset_id
  FROM data.v023_resolved_daily_bar
  WHERE dataset_publication_id = :dataset_id
), membership_security AS (
  SELECT DISTINCT event.security_id
  FROM catalog.v022_universe_membership_event event
  JOIN catalog.v022_universe_change_batch batch
    ON batch.universe_change_batch_id = event.universe_change_batch_id
  WHERE batch.universe_membership_ledger_id = :ledger_id
), source_security AS (
  SELECT security.security_id
  FROM dataset_assets asset
  JOIN catalog.security security ON security.legacy_asset_id = asset.asset_id
  UNION
  SELECT security_id FROM membership_security
), latest_profile AS (
  SELECT DISTINCT ON (profile.security_id)
    profile.security_id, profile.symbol, profile.venue_mic,
    profile.calendar_key, profile.asset_class, profile.instrument_type,
    profile.tradability, profile.created_at
  FROM catalog.security_profile profile
  ORDER BY profile.security_id, profile.created_at DESC,
           profile.asset_registry_release_id DESC
), latest_membership_symbol AS (
  SELECT DISTINCT ON (event.security_id) event.security_id, event.source_symbol
  FROM catalog.v022_universe_membership_event event
  JOIN catalog.v022_universe_change_batch batch
    ON batch.universe_change_batch_id = event.universe_change_batch_id
  WHERE batch.universe_membership_ledger_id = :ledger_id
  ORDER BY event.security_id, event.effective_session DESC, event.ordinal DESC
)
SELECT security.legacy_asset_id,
       security.security_id AS legacy_security_id,
       security.security_key,
       security.name,
       security.status AS legacy_status,
       COALESCE(profile.symbol, membership_symbol.source_symbol) AS provider_symbol,
       COALESCE(profile.venue_mic, 'UNRESOLVED') AS venue_mic,
       security.currency,
       COALESCE(profile.calendar_key, 'XNYS') AS calendar_key,
       COALESCE(profile.asset_class, 'Equity') AS asset_class,
       COALESCE(profile.instrument_type, security.instrument_type) AS instrument_type,
       COALESCE(profile.tradability, 'historical_evidence_only') AS tradability
FROM source_security source
JOIN catalog.security security ON security.security_id = source.security_id
LEFT JOIN latest_profile profile ON profile.security_id = security.security_id
LEFT JOIN latest_membership_symbol membership_symbol
  ON membership_symbol.security_id = security.security_id
ORDER BY security.security_id
"""

BAR_QUERY = """
SELECT asset_id AS legacy_asset_id,
       session_date,
       open_raw AS open_provider_split_normalized,
       high_raw AS high_provider_split_normalized,
       low_raw AS low_provider_split_normalized,
       close_raw AS close_provider_split_normalized,
       volume_raw AS volume_provider_split_normalized,
       adj_close AS provider_adj_close_evidence,
       adjustment_factor AS legacy_adjustment_factor_evidence
FROM data.v023_resolved_daily_bar
WHERE dataset_publication_id = :dataset_id
  AND session_date >= :year_start
  AND session_date < :year_end
ORDER BY asset_id, session_date
"""

MEMBERSHIP_QUERY = """
SELECT event.universe_membership_event_id AS legacy_event_id,
       event.security_id AS legacy_security_id,
       event.event_type,
       event.source_symbol,
       event.effective_session,
       event.announced_at,
       event.evidence_status,
       event.reason_code,
       batch.source_row_sha256,
       batch.source_member_count
FROM catalog.v022_universe_membership_event event
JOIN catalog.v022_universe_change_batch batch
  ON batch.universe_change_batch_id = event.universe_change_batch_id
WHERE batch.universe_membership_ledger_id = :ledger_id
ORDER BY event.effective_session, event.ordinal, event.universe_membership_event_id
"""

LIFECYCLE_QUERY = """
SELECT security_lifecycle_event_id AS legacy_event_id,
       security_id AS legacy_security_id,
       event_type, event_status, announced_at, effective_session,
       last_trading_session, settlement_session, selectable_after,
       tradable_after, valuation_state_after, evidence_count,
       settlement_leg_count, event_document, event_fingerprint
FROM catalog.v022_security_lifecycle_event
ORDER BY effective_session, security_lifecycle_event_id
"""

ACTION_QUERY = """
WITH RECURSIVE dataset_chain AS (
  SELECT CAST(:dataset_id AS uuid) AS dataset_publication_id
  UNION ALL
  SELECT binding.base_dataset_publication_id
  FROM data.v023_dataset_overlay_binding binding
  JOIN dataset_chain child
    ON child.dataset_publication_id = binding.overlay_dataset_publication_id
)
SELECT action.dataset_publication_id AS source_dataset_publication_id,
       action.asset_id AS legacy_asset_id,
       action.effective_date,
       action.cash_dividend,
       CAST(0 AS numeric) AS capital_gain_distribution,
       action.split_ratio
FROM data.corporate_action action
WHERE action.dataset_publication_id IN (
  SELECT dataset_publication_id FROM dataset_chain
)
UNION ALL
SELECT gain.dataset_publication_id AS source_dataset_publication_id,
       gain.asset_id AS legacy_asset_id,
       gain.effective_date,
       CAST(0 AS numeric) AS cash_dividend,
       gain.capital_gain_distribution,
       CAST(0 AS numeric) AS split_ratio
FROM data.v023_capital_gain_distribution gain
WHERE gain.dataset_publication_id IN (
  SELECT dataset_publication_id FROM dataset_chain
)
ORDER BY legacy_asset_id, effective_date, source_dataset_publication_id
"""

IDENTIFIER_QUERY = """
SELECT security_identifier_id AS legacy_identifier_id,
       security_id AS legacy_security_id,
       provider_scope,
       identifier_type,
       identifier_value,
       valid_from,
       valid_to
FROM catalog.security_identifier
ORDER BY security_id, provider_scope, identifier_type, identifier_value, valid_from
"""

ACTION_COVERAGE_QUERY = """
WITH RECURSIVE dataset_chain AS (
  SELECT CAST(:dataset_id AS uuid) AS dataset_publication_id
  UNION ALL
  SELECT binding.base_dataset_publication_id
  FROM data.v023_dataset_overlay_binding binding
  JOIN dataset_chain child
    ON child.dataset_publication_id = binding.overlay_dataset_publication_id
)
SELECT publication.dataset_publication_id,
       publication.coverage_start,
       publication.coverage_end
FROM dataset_chain chain
JOIN data.dataset_publication publication
  ON publication.dataset_publication_id = chain.dataset_publication_id
WHERE NOT EXISTS (
  SELECT 1
  FROM data.v023_dataset_overlay_binding binding
  WHERE binding.overlay_dataset_publication_id = publication.dataset_publication_id
)
ORDER BY publication.coverage_start
LIMIT 1
"""


def main() -> int:
    arguments = _parser().parse_args()
    output_root = arguments.output_root.resolve()
    object_root = output_root / "objects"
    manifest_root = output_root / "manifests"
    object_root.mkdir(parents=True, exist_ok=True)
    manifest_root.mkdir(parents=True, exist_ok=True)

    source_engine = create_engine(arguments.source_database_url, pool_pre_ping=True)
    extracted_at = datetime.now(UTC)
    try:
        with source_engine.connect() as connection, connection.begin():
            connection.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            source = _source_release(
                connection,
                arguments.dataset_id,
                arguments.ledger_id,
                universe_mode=arguments.universe_mode,
            )
            identities = pd.read_sql_query(
                text(IDENTITY_QUERY),
                connection,
                params={
                    "dataset_id": arguments.dataset_id,
                    "ledger_id": arguments.ledger_id,
                },
            )
            if arguments.universe_mode == "fixed_dataset_assets":
                dataset_assets = pd.read_sql_query(
                    text(DATASET_ASSET_QUERY),
                    connection,
                    params={"dataset_id": arguments.dataset_id},
                )
                allowed_assets = set(dataset_assets["legacy_asset_id"].astype(str))
                identities = identities.loc[
                    identities["legacy_asset_id"].astype(str).isin(allowed_assets)
                ].copy()
            identities = _add_v024_identities(identities)
            source["identity_count"] = len(identities)
            legacy_to_security = dict(
                zip(
                    identities["legacy_asset_id"].astype(str),
                    identities["security_sid"].astype(str),
                    strict=True,
                )
            )
            legacy_to_listing = dict(
                zip(
                    identities["legacy_asset_id"].astype(str),
                    identities["listing_sid"].astype(str),
                    strict=True,
                )
            )
            security_id_map = dict(
                zip(
                    identities["legacy_security_id"].astype(str),
                    identities["security_sid"].astype(str),
                    strict=True,
                )
            )
            objects: list[dict[str, Any]] = []
            objects.append(
                _write_content_addressed_parquet(
                    identities,
                    object_root=object_root,
                    role="identity_map",
                    logical_partition="all",
                )
            )
            bar_rows = 0
            start_year = pd.Timestamp(source["coverage_start"]).year
            end_year = pd.Timestamp(source["coverage_end"]).year
            for year in range(start_year, end_year + 1):
                bars = pd.read_sql_query(
                    text(BAR_QUERY),
                    connection,
                    params={
                        "dataset_id": arguments.dataset_id,
                        "year_start": f"{year}-01-01",
                        "year_end": f"{year + 1}-01-01",
                    },
                )
                if bars.empty:
                    continue
                bars["legacy_asset_id"] = bars["legacy_asset_id"].astype(str)
                bars.insert(0, "listing_sid", bars["legacy_asset_id"].map(legacy_to_listing))
                bars.insert(1, "security_sid", bars["legacy_asset_id"].map(legacy_to_security))
                if bars[["listing_sid", "security_sid"]].isna().any(axis=None):
                    raise ValueError("Legacy Bar export contains an unresolved v0.24 identity")
                for column in (
                    "open_provider_split_normalized",
                    "high_provider_split_normalized",
                    "low_provider_split_normalized",
                    "close_provider_split_normalized",
                    "volume_provider_split_normalized",
                    "provider_adj_close_evidence",
                    "legacy_adjustment_factor_evidence",
                ):
                    bars[column] = pd.to_numeric(bars[column], errors="raise")
                bar_rows += len(bars)
                objects.append(
                    _write_content_addressed_parquet(
                        bars,
                        object_root=object_root,
                        role="market_daily_legacy_evidence",
                        logical_partition=f"year={year}",
                    )
                )
            if bar_rows != int(source["row_count"]):
                raise ValueError(
                    f"Resolved legacy Bar count differs: expected={source['row_count']}, "
                    f"observed={bar_rows}"
                )

            actions = pd.read_sql_query(
                text(ACTION_QUERY),
                connection,
                params={"dataset_id": arguments.dataset_id},
            )
            if not actions.empty:
                actions["legacy_asset_id"] = actions["legacy_asset_id"].astype(str)
                actions.insert(0, "listing_sid", actions["legacy_asset_id"].map(legacy_to_listing))
                actions.insert(
                    1, "security_sid", actions["legacy_asset_id"].map(legacy_to_security)
                )
                if actions[["listing_sid", "security_sid"]].isna().any(axis=None):
                    raise ValueError("Corporate-action evidence has an unresolved v0.24 identity")
                actions = (
                    actions.groupby(
                        ["listing_sid", "security_sid", "legacy_asset_id", "effective_date"],
                        as_index=False,
                    )
                    .agg(
                        {
                            "source_dataset_publication_id": lambda values: tuple(
                                sorted({str(value) for value in values})
                            ),
                            "cash_dividend": "sum",
                            "capital_gain_distribution": "sum",
                            "split_ratio": "sum",
                        }
                    )
                    .sort_values(["listing_sid", "effective_date"])
                )
                for column in (
                    "cash_dividend",
                    "capital_gain_distribution",
                    "split_ratio",
                ):
                    actions[column] = pd.to_numeric(actions[column], errors="raise")
            objects.append(
                _write_content_addressed_parquet(
                    actions,
                    object_root=object_root,
                    role="corporate_action_evidence",
                    logical_partition="all",
                )
            )

            action_coverage = (
                connection.execute(
                    text(ACTION_COVERAGE_QUERY),
                    {"dataset_id": arguments.dataset_id},
                )
                .mappings()
                .one()
            )
            source["action_coverage_start"] = action_coverage["coverage_start"]
            source["action_coverage_end"] = action_coverage["coverage_end"]
            source["corporate_action_count"] = len(actions)

            identifiers = pd.read_sql_query(text(IDENTIFIER_QUERY), connection)
            identifiers["legacy_security_id"] = identifiers["legacy_security_id"].astype(str)
            identifiers = identifiers.loc[
                identifiers["legacy_security_id"].isin(security_id_map)
            ].copy()
            identifiers.insert(
                0, "security_sid", identifiers["legacy_security_id"].map(security_id_map)
            )
            identifiers.insert(
                1,
                "listing_sid",
                identifiers["legacy_security_id"].map(
                    dict(
                        zip(
                            identities["legacy_security_id"].astype(str),
                            identities["listing_sid"].astype(str),
                            strict=True,
                        )
                    )
                ),
            )
            objects.append(
                _write_content_addressed_parquet(
                    identifiers,
                    object_root=object_root,
                    role="identifier_interval_evidence",
                    logical_partition="all",
                )
            )
            source["identifier_evidence_count"] = len(identifiers)

            if arguments.universe_mode == "reconstructed_membership":
                membership = pd.read_sql_query(
                    text(MEMBERSHIP_QUERY),
                    connection,
                    params={"ledger_id": arguments.ledger_id},
                )
                membership["legacy_security_id"] = membership["legacy_security_id"].astype(str)
                membership.insert(
                    0, "security_sid", membership["legacy_security_id"].map(security_id_map)
                )
                if membership["security_sid"].isna().any():
                    raise ValueError("Membership evidence contains an unresolved v0.24 Security")
                objects.append(
                    _write_content_addressed_parquet(
                        membership,
                        object_root=object_root,
                        role="membership_event_evidence",
                        logical_partition="all",
                    )
                )

            lifecycle = pd.read_sql_query(text(LIFECYCLE_QUERY), connection)
            if not lifecycle.empty:
                lifecycle["legacy_security_id"] = lifecycle["legacy_security_id"].astype(str)
                lifecycle.insert(
                    0, "security_sid", lifecycle["legacy_security_id"].map(security_id_map)
                )
                # A lifecycle event outside this Dataset's population remains source
                # evidence but cannot enter the activated Asset Pool.
                lifecycle["resolved_in_dataset"] = lifecycle["security_sid"].notna()
                objects.append(
                    _write_content_addressed_parquet(
                        lifecycle,
                        object_root=object_root,
                        role="lifecycle_event_evidence",
                        logical_partition="all",
                    )
                )
    finally:
        source_engine.dispose()

    extraction_fingerprint = sha256_hexdigest(
        {
            "schema_version": SCHEMA_VERSION,
            "dataset_id": arguments.dataset_id,
            "ledger_id": arguments.ledger_id,
            "universe_mode": arguments.universe_mode,
            "queries": {
                "identity": IDENTITY_QUERY,
                "dataset_assets": DATASET_ASSET_QUERY,
                "bar": BAR_QUERY,
                "action": ACTION_QUERY,
                "action_coverage": ACTION_COVERAGE_QUERY,
                "identifier": IDENTIFIER_QUERY,
                "membership": (
                    MEMBERSHIP_QUERY
                    if arguments.universe_mode == "reconstructed_membership"
                    else None
                ),
                "lifecycle": LIFECYCLE_QUERY,
            },
        }
    )
    schema_fingerprint = sha256_hexdigest(
        {
            item["role"]: item["schema"]
            for item in sorted(objects, key=lambda value: (value["role"], value["partition"]))
        }
    )
    source_release_key = (
        f"{source['dataset_key']}:{source['version_number']}:"
        f"membership-ledger:{source['ledger_version']}"
        if arguments.universe_mode == "reconstructed_membership"
        else f"{source['dataset_key']}:{source['version_number']}:fixed-dataset-assets"
    )
    export_document = {
        "schema_version": SCHEMA_VERSION,
        "source_system_key": "MigratoryBird-v0.23-read-only",
        "source_release_key": source_release_key,
        "source_database_identity": "style_rotation (v0.23 retained migration source)",
        "source_dataset_publication_id": arguments.dataset_id,
        "source_membership_ledger_id": arguments.ledger_id,
        "universe_mode": arguments.universe_mode,
        "extracted_at": extracted_at.isoformat(),
        "knowledge_cutoff_at": (
            datetime.combine(source["coverage_end"], datetime.min.time(), tzinfo=UTC).isoformat()
        ),
        "source_schema_fingerprint": schema_fingerprint,
        "extraction_fingerprint": extraction_fingerprint,
        "source_summary": _json_ready(source),
        "objects": sorted(objects, key=lambda value: (value["role"], value["partition"])),
        "claims": {
            "exact_provider_raw": False,
            "provider_native_pit": False,
            "canonical_v024_market_daily_bar": False,
            "legacy_adjusted_prices_are_canonical": False,
        },
        "next_gate": (
            "validate corporate-action evidence and recompute the sole v0.24 transparent "
            "total-return coordinate before publishing market_daily_bar"
        ),
    }
    export_bytes = _json_bytes(export_document)
    export_hash = hashlib.sha256(export_bytes).hexdigest()
    export_path = manifest_root / export_hash[:2] / f"{export_hash}.json"
    _write_verified(export_path, export_bytes)
    qualified = QualifiedImportManifest(
        source_system_key="migratorybird_v023_read_only",
        source_release_key=export_document["source_release_key"],
        source_schema_fingerprint=schema_fingerprint,
        extraction_fingerprint=extraction_fingerprint,
        extracted_at=extracted_at,
        knowledge_cutoff_at=datetime.combine(
            source["coverage_end"], datetime.min.time(), tzinfo=UTC
        ),
        media_type="application/vnd.migratorybird.qualified-history-manifest+json",
        byte_count=len(export_bytes),
        row_count=int(source["row_count"]),
        object_uri=export_path.relative_to(output_root).as_posix(),
        content_hash=export_hash,
        reconciliation_document={
            "status": "staging_export_reconciled",
            "dataset_row_count": int(source["row_count"]),
            "dataset_asset_count": int(source["asset_count"]),
            "membership_event_count": int(source["membership_event_count"]),
            "corporate_action_count": int(source["corporate_action_count"]),
            "identifier_evidence_count": int(source["identifier_evidence_count"]),
            "action_coverage_end": source["action_coverage_end"].isoformat(),
            "object_count": len(objects),
            "canonical_adjusted_columns": "not_imported",
            "provider_adjusted_close": "evidence_only",
        },
        approval_document={
            "review_status": "approved",
            "reviewed_by": arguments.reviewed_by,
            "provider_raw_claim": False,
            "provider_pit_claim": False,
            "known_limitations": [
                "retrospective_price_snapshot",
                (
                    "evidence_backed_reconstructed_membership_not_provider_native_pit"
                    if arguments.universe_mode == "reconstructed_membership"
                    else "fixed_universe_membership_is_not_provider_native_pit"
                ),
                "historical_actions_are_reviewed_legacy_evidence_not_provider_raw",
                "canonical_research_tail_is_limited_to_the_action_evidence_coverage",
                "legacy_adjusted_columns_are_not_v0.24_canonical",
            ],
        },
    )
    qualified_path = output_root / "qualified-import.v0.24.json"
    _write_verified(qualified_path, _json_bytes(qualified.model_dump(mode="json")))
    import_snapshot_id = None
    if arguments.target_database_url:
        target_engine = create_postgres_engine(arguments.target_database_url)
        try:
            import_snapshot_id = V024BaselineRepository(target_engine).record_qualified_import(
                qualified,
                payload_path=export_path,
            )
        finally:
            target_engine.dispose()
    print(
        json.dumps(
            {
                "status": "qualified_history_exported",
                "qualified_import_manifest": str(qualified_path),
                "export_manifest": str(export_path),
                "import_snapshot_id": (
                    None if import_snapshot_id is None else str(import_snapshot_id)
                ),
                "source_row_count": int(source["row_count"]),
                "source_asset_count": int(source["asset_count"]),
                "object_count": len(objects),
                "canonical_revision_published": False,
            },
            sort_keys=True,
        )
    )
    return 0


def _source_release(
    connection: Connection,
    dataset_id: str,
    ledger_id: str,
    *,
    universe_mode: str,
) -> dict[str, Any]:
    dataset = (
        connection.execute(
            text(
                "SELECT dataset_key,version_number,coverage_start,coverage_end,row_count "
                "FROM data.dataset_publication WHERE dataset_publication_id=:id"
            ),
            {"id": dataset_id},
        )
        .mappings()
        .one_or_none()
    )
    if dataset is None:
        raise LookupError("Source Dataset publication was not found")
    observed = (
        connection.execute(
            text(
                "SELECT count(*) AS row_count,count(DISTINCT asset_id) AS asset_count,"
                "min(session_date) AS coverage_start,max(session_date) AS coverage_end "
                "FROM data.v023_resolved_daily_bar WHERE dataset_publication_id=:id"
            ),
            {"id": dataset_id},
        )
        .mappings()
        .one()
    )
    if any(
        dataset[key] != observed[key] for key in ("row_count", "coverage_start", "coverage_end")
    ):
        raise ValueError("Source logical Dataset metadata differs from its resolved rows")
    if universe_mode == "fixed_dataset_assets":
        return {
            **dict(dataset),
            "asset_count": int(observed["asset_count"]),
            "membership_universe_key": "fixed_dataset_assets",
            "ledger_version": None,
            "membership_event_count": 0,
        }
    ledger = (
        connection.execute(
            text(
                "SELECT universe_key,version_number,coverage_start,coverage_end,event_count "
                "FROM catalog.v022_universe_membership_ledger "
                "WHERE universe_membership_ledger_id=:id"
            ),
            {"id": ledger_id},
        )
        .mappings()
        .one_or_none()
    )
    if ledger is None:
        raise LookupError("Source membership ledger was not found")
    if ledger["coverage_end"] != dataset["coverage_end"]:
        raise ValueError("Source Dataset and membership ledger coverage tails differ")
    return {
        **dict(dataset),
        "asset_count": int(observed["asset_count"]),
        "membership_universe_key": ledger["universe_key"],
        "ledger_version": int(ledger["version_number"]),
        "membership_event_count": int(ledger["event_count"]),
    }


def _add_v024_identities(frame: pd.DataFrame) -> pd.DataFrame:
    result = frame.copy()
    if result.empty or result["legacy_security_id"].duplicated().any():
        raise ValueError("Legacy identity source must contain one row per Security")
    security_sids: list[str] = []
    listing_sids: list[str] = []
    for row in result.itertuples(index=False):
        security_sid = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:security:{row.security_key}:{row.legacy_security_id}",
        )
        listing_sid = uuid.uuid5(
            uuid.NAMESPACE_URL,
            "MigratoryBird-v0.24:listing:"
            f"{security_sid}:{row.venue_mic}:{row.currency}:{row.calendar_key}",
        )
        security_sids.append(str(security_sid))
        listing_sids.append(str(listing_sid))
    result.insert(0, "security_sid", security_sids)
    result.insert(1, "listing_sid", listing_sids)
    result["identity_rule"] = "v0.24_new_identity_from_reviewed_legacy_evidence"
    return result


def _write_content_addressed_parquet(
    frame: pd.DataFrame,
    *,
    object_root: Path,
    role: str,
    logical_partition: str,
) -> dict[str, Any]:
    frame = _parquet_safe(frame)
    descriptor, name = tempfile.mkstemp(prefix=".v024-import-", suffix=".parquet", dir=object_root)
    os.close(descriptor)
    temporary = Path(name)
    try:
        frame.to_parquet(temporary, index=False, compression="zstd")
        content_hash = _file_hash(temporary)
        target = object_root / content_hash[:2] / f"{content_hash}.parquet"
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if _file_hash(target) != content_hash:
                raise ValueError("Existing content-addressed import object is corrupt")
            temporary.unlink()
        else:
            os.replace(temporary, target)
        return {
            "role": role,
            "partition": logical_partition,
            "content_hash": content_hash,
            "object_uri": target.relative_to(object_root.parent).as_posix(),
            "byte_count": target.stat().st_size,
            "row_count": len(frame),
            "schema": tuple((column, str(dtype)) for column, dtype in frame.dtypes.items()),
        }
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _parquet_safe(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize PostgreSQL UUID/JSON Python objects without changing evidence."""

    result = frame.copy()
    for column in result.select_dtypes(include=["object", "str"]).columns:
        sample = next(
            (
                value
                for value in result[column]
                if value is not None and not (isinstance(value, float) and pd.isna(value))
            ),
            None,
        )
        if isinstance(sample, uuid.UUID):
            result[column] = result[column].map(lambda value: None if value is None else str(value))
        elif isinstance(sample, (dict, list)):
            result[column] = result[column].map(
                lambda value: (
                    None
                    if value is None
                    else json.dumps(value, sort_keys=True, separators=(",", ":"))
                )
            )
    return result


def _file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _json_bytes(document: Any) -> bytes:
    return (
        json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def _json_ready(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def _write_verified(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != payload:
            raise ValueError(f"Existing export differs: {path}")
        return
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        temporary.write_bytes(payload)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-database-url", required=True)
    parser.add_argument("--target-database-url")
    parser.add_argument("--dataset-id", default=DEFAULT_DATASET_ID)
    parser.add_argument("--ledger-id", default=DEFAULT_LEDGER_ID)
    parser.add_argument(
        "--universe-mode",
        choices=("reconstructed_membership", "fixed_dataset_assets"),
        default="reconstructed_membership",
    )
    parser.add_argument("--reviewed-by", required=True)
    parser.add_argument(
        "--output-root",
        type=Path,
        default=Path("data/v024/qualified-history"),
    )
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
