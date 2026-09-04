"""Import reviewed v0.24 identity/membership metadata without activating it."""

from __future__ import annotations

import argparse
import hashlib
import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import Connection, Table, insert, select

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.baseline import QualifiedImportManifest
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.persistence.v024_schema import V024_METADATA

_ARTIFACT = V024_METADATA.tables["lineage.artifact"]
_DEPENDENCY = V024_METADATA.tables["lineage.artifact_dependency"]
_IMPORT = V024_METADATA.tables["data.qualified_import_snapshot"]
_SECURITY = V024_METADATA.tables["catalog.security"]
_LISTING = V024_METADATA.tables["catalog.listing"]
_IDENTIFIER = V024_METADATA.tables["catalog.identifier_interval"]
_UNIVERSE = V024_METADATA.tables["catalog.universe_definition"]
_LIFECYCLE = V024_METADATA.tables["catalog.security_lifecycle_event"]
_MEMBERSHIP_REVISION = V024_METADATA.tables["data.membership_revision"]
_MEMBERSHIP = V024_METADATA.tables["data.universe_membership_interval"]


def main() -> int:
    arguments = _parser().parse_args()
    qualified_path = arguments.qualified_import.resolve()
    qualified = QualifiedImportManifest.model_validate_json(
        qualified_path.read_text(encoding="utf-8")
    )
    export_path = qualified_path.parent / qualified.object_uri
    _verify_file(export_path, qualified.content_hash, qualified.byte_count)
    export = json.loads(export_path.read_text(encoding="utf-8"))
    if export["claims"] != {
        "canonical_v024_market_daily_bar": False,
        "exact_provider_raw": False,
        "legacy_adjusted_prices_are_canonical": False,
        "provider_native_pit": False,
    }:
        raise ValueError("Qualified history claims changed or became stronger")
    universe_mode = export.get("universe_mode", "reconstructed_membership")
    if universe_mode not in {"reconstructed_membership", "fixed_dataset_assets"}:
        raise ValueError(f"Unknown qualified-import universe mode: {universe_mode}")
    objects = {(item["role"], item["partition"]): item for item in export["objects"]}
    identities = _load_object(
        qualified_path.parent,
        objects[("identity_map", "all")],
    )
    identifier_evidence = _load_object(
        qualified_path.parent,
        objects[("identifier_interval_evidence", "all")],
    )
    membership_events = (
        _load_object(
            qualified_path.parent,
            objects[("membership_event_evidence", "all")],
        )
        if universe_mode == "reconstructed_membership"
        else None
    )
    lifecycle = _load_object(
        qualified_path.parent,
        objects[("lifecycle_event_evidence", "all")],
    )
    listing_coverage = _listing_coverage(qualified_path.parent, objects)
    intervals = (
        _membership_intervals(membership_events, qualified.extracted_at)
        if membership_events is not None
        else []
    )
    identity_object = objects[("identity_map", "all")]

    import_snapshot_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"MigratoryBird-v0.24:qualified-import:{qualified.semantic_fingerprint}",
    )
    universe_id = None
    membership_revision_id = None
    membership_artifact_id = None
    dependency_id = None
    membership_object = None
    membership_fingerprint = None
    if universe_mode == "reconstructed_membership":
        universe_document = {
            "source": qualified.source_release_key,
            "membership_mode": "evidence_backed_reconstruction",
            "effective_time": "source event effective_session",
            "knowledge_time": "legacy announcement unavailable; import extracted_at retained",
            "pit_claim": False,
            "activation": "forbidden_until_profile_quality_gate_passes",
        }
        methodology_fingerprint = sha256_hexdigest(universe_document)
        universe_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:universe:sp500-historical:{methodology_fingerprint}",
        )
        membership_object = objects[("membership_event_evidence", "all")]
        membership_fingerprint = sha256_hexdigest(
            {
                "source_object": membership_object["content_hash"],
                "interval_rule": "seed_or_add_inclusive_remove_exclusive_v1",
                "universe_definition_id": universe_id,
            }
        )
        membership_revision_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:membership-revision:{membership_fingerprint}",
        )
        membership_artifact_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:artifact:membership-revision:{membership_fingerprint}",
        )
        dependency_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:dependency:{membership_artifact_id}:{import_snapshot_id}",
        )
    engine = create_postgres_engine(arguments.database_url)
    try:
        with engine.begin() as connection:
            import_record = connection.execute(
                select(_IMPORT.c.artifact_id).where(
                    _IMPORT.c.import_snapshot_id == import_snapshot_id
                )
            ).one_or_none()
            if import_record is None:
                raise LookupError("Qualified import must be registered before metadata import")
            security_rows = _security_rows(identities)
            listing_rows = _listing_rows(identities, listing_coverage)
            identifier_rows = _legacy_identifier_rows(
                identities,
                listing_coverage,
                identity_object_hash=str(identity_object["content_hash"]),
            )
            identifier_rows.extend(
                _provider_symbol_hint_rows(
                    identities,
                    identifier_evidence,
                    listing_coverage,
                    evidence_object_hash=str(
                        objects[("identifier_interval_evidence", "all")]["content_hash"]
                    ),
                )
            )
            _insert_identical_rows(connection, _SECURITY, ("security_sid",), security_rows)
            _insert_identical_rows(connection, _LISTING, ("listing_sid",), listing_rows)
            _insert_identical_rows(
                connection,
                _IDENTIFIER,
                ("identifier_interval_id",),
                identifier_rows,
            )
            existing = (
                connection.scalar(
                    select(_MEMBERSHIP_REVISION.c.membership_revision_id).where(
                        _MEMBERSHIP_REVISION.c.membership_revision_id == membership_revision_id
                    )
                )
                if membership_revision_id is not None
                else None
            )
            if membership_revision_id is not None and existing is not None:
                print(
                    json.dumps(
                        {
                            "status": "reused",
                            "membership_revision_id": str(membership_revision_id),
                            "listing_count": len(listing_rows),
                            "identifier_interval_count": len(identifier_rows),
                        },
                        sort_keys=True,
                    )
                )
                return 0
            if membership_revision_id is not None:
                assert universe_id is not None
                assert membership_artifact_id is not None
                assert dependency_id is not None
                assert membership_object is not None
                assert membership_fingerprint is not None
                _insert_identical_rows(
                    connection,
                    _UNIVERSE,
                    ("universe_definition_id",),
                    [
                        {
                            "universe_definition_id": universe_id,
                            "universe_key": "sp500_historical_free_research",
                            "membership_mode": "reconstructed",
                            "methodology_document": universe_document,
                            "methodology_fingerprint": methodology_fingerprint,
                        }
                    ],
                )
                connection.execute(
                    insert(_ARTIFACT).values(
                        artifact_id=membership_artifact_id,
                        artifact_type="membership_revision",
                        artifact_key=f"sp500_historical_free_research:{membership_fingerprint}",
                        semantic_fingerprint=membership_fingerprint,
                        content_hash=membership_object["content_hash"],
                        storage_uri=membership_object["object_uri"],
                        metadata_document={
                            "interval_rule": "seed_or_add_inclusive_remove_exclusive_v1",
                            "qualified_import_snapshot_id": str(import_snapshot_id),
                        },
                        published_at=qualified.extracted_at,
                    )
                )
                connection.execute(
                    insert(_DEPENDENCY).values(
                        artifact_dependency_id=dependency_id,
                        artifact_id=membership_artifact_id,
                        depends_on_artifact_id=import_record.artifact_id,
                        role="qualified_import",
                        ordinal=0,
                    )
                )
                coverage_start = min(item["effective_from"] for item in intervals)
                coverage_end = datetime.fromisoformat(
                    export["source_summary"]["coverage_end"]
                ).date()
                connection.execute(
                    insert(_MEMBERSHIP_REVISION).values(
                        membership_revision_id=membership_revision_id,
                        universe_definition_id=universe_id,
                        artifact_id=membership_artifact_id,
                        knowledge_cutoff_at=qualified.knowledge_cutoff_at,
                        coverage_start=coverage_start,
                        coverage_end=coverage_end,
                        content_fingerprint=membership_fingerprint,
                        disclosure_document={
                            "provider_pit_claim": False,
                            "knowledge_class": "evidence_backed_reconstruction",
                            "legacy_announced_at_available": False,
                            "known_limitations": qualified.approval_document["known_limitations"],
                        },
                    )
                )
                connection.execute(
                    insert(_MEMBERSHIP),
                    [
                        {
                            "membership_revision_id": membership_revision_id,
                            "universe_definition_id": universe_id,
                            **item,
                        }
                        for item in intervals
                    ],
                )
            lifecycle_rows = _lifecycle_rows(
                lifecycle,
                qualified.extracted_at,
                import_snapshot_id,
            )
            _insert_identical_rows(
                connection,
                _LIFECYCLE,
                ("lifecycle_event_id",),
                lifecycle_rows,
            )
        print(
            json.dumps(
                {
                    "status": "imported_not_activated",
                    "security_count": len(identities),
                    "listing_count": len(listing_rows),
                    "identifier_interval_count": len(identifier_rows),
                    "membership_interval_count": len(intervals),
                    "lifecycle_event_count": len(lifecycle_rows),
                    "universe_definition_id": (None if universe_id is None else str(universe_id)),
                    "membership_revision_id": (
                        None if membership_revision_id is None else str(membership_revision_id)
                    ),
                    "universe_mode": universe_mode,
                    "provider_pit_claim": False,
                    "canonical_market_revision_published": False,
                },
                sort_keys=True,
            )
        )
    finally:
        engine.dispose()
    return 0


def _security_rows(frame: pd.DataFrame) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in frame.to_dict(orient="records"):
        rows.append(
            {
                "security_sid": uuid.UUID(str(item["security_sid"])),
                "security_key": f"v024:{item['security_key']}",
                "name": str(item["name"]),
                "asset_class": str(item["asset_class"]).lower().replace(" ", "_"),
                "instrument_type": str(item["instrument_type"]).lower().replace(" ", "_"),
                "status": str(item["legacy_status"]),
            }
        )
    return rows


def _listing_rows(
    identities: pd.DataFrame,
    coverage: dict[str, tuple[Any, Any]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in identities.to_dict(orient="records"):
        listing_sid = str(item["listing_sid"])
        if listing_sid not in coverage:
            continue
        first_session, last_session = coverage[listing_sid]
        rows.append(
            {
                "listing_sid": uuid.UUID(listing_sid),
                "security_sid": uuid.UUID(str(item["security_sid"])),
                "venue_mic": str(item["venue_mic"]),
                "currency": str(item["currency"]),
                "calendar_key": str(item["calendar_key"]),
                "valid_from": first_session,
                # The export does not prove a terminal listing date.  Last Bar is
                # coverage evidence, not a validity end.
                "valid_to": None,
            }
        )
    return rows


def _legacy_identifier_rows(
    identities: pd.DataFrame,
    coverage: dict[str, tuple[Any, Any]],
    *,
    identity_object_hash: str,
) -> list[dict[str, Any]]:
    """Bind each reviewed history row to its exact legacy source identifier.

    A current Yahoo ticker is not assumed to have named a Security for its full
    history.  The qualified legacy asset UUID, however, is the exact identifier
    used by every exported Bar and therefore safely resolves the migration
    source without inventing ticker validity.
    """

    rows: list[dict[str, Any]] = []
    for item in identities.to_dict(orient="records"):
        listing_sid = str(item["listing_sid"])
        if listing_sid not in coverage:
            continue
        valid_from, last_observed = coverage[listing_sid]
        identifier_value = str(item["legacy_asset_id"])
        evidence = {
            "identity_object_hash": identity_object_hash,
            "legacy_asset_id": identifier_value,
            "listing_sid": listing_sid,
            "valid_from": valid_from,
            "valid_to": last_observed + timedelta(days=1),
        }
        fingerprint = sha256_hexdigest(evidence)
        rows.append(
            {
                "identifier_interval_id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"MigratoryBird-v0.24:identifier:{fingerprint}",
                ),
                "security_sid": uuid.UUID(str(item["security_sid"])),
                "listing_sid": uuid.UUID(listing_sid),
                "provider_key": "migratorybird_v023_qualified",
                "identifier_type": "legacy_asset_id",
                "identifier_value": identifier_value,
                "valid_from": valid_from,
                "valid_to": last_observed + timedelta(days=1),
                "evidence_fingerprint": fingerprint,
            }
        )
    return rows


def _provider_symbol_hint_rows(
    identities: pd.DataFrame,
    evidence: pd.DataFrame,
    coverage: dict[str, tuple[Any, Any]],
    *,
    evidence_object_hash: str,
) -> list[dict[str, Any]]:
    """Import reviewed Yahoo symbols as acquisition hints, never dated identity truth.

    The migrated evidence does not prove when a ticker began or stopped naming a
    Security.  Treating it as a canonical ``provider_symbol`` interval would
    therefore manufacture temporal identity.  WP2.3 may use this weaker hint to
    make a request, but only a captured response plus the reviewed mapping may
    publish the dated current provider identifier used by a production release.
    """

    yahoo = evidence.loc[
        (evidence["provider_scope"].astype(str) == "yahoo_yfinance")
        & (evidence["identifier_type"].astype(str) == "provider_symbol")
    ].copy()
    if yahoo.empty:
        # The fixed ETF export predates a separate Yahoo-identifier evidence
        # role, but its reviewed identity map contains the exact acquisition
        # symbol.  It is still only a hint and receives no validity claim.
        yahoo = identities[["security_sid", "provider_symbol"]].rename(
            columns={"provider_symbol": "identifier_value"}
        )
    if yahoo["security_sid"].astype(str).duplicated().any():
        raise ValueError("Qualified import has multiple Yahoo symbols for one Security")
    identity_by_security = {
        str(item["security_sid"]): item for item in identities.to_dict(orient="records")
    }
    rows: list[dict[str, Any]] = []
    for item in yahoo.to_dict(orient="records"):
        security_sid = str(item["security_sid"])
        identity = identity_by_security.get(security_sid)
        if identity is None:
            raise ValueError("Yahoo acquisition hint does not resolve to the identity map")
        value = str(item["identifier_value"]).strip().upper()
        identity_value = str(identity["provider_symbol"]).strip().upper()
        if not value or value.replace("-", ".") != identity_value.replace("-", "."):
            raise ValueError("Yahoo acquisition hint disagrees with the reviewed identity map")
        listing_sid = str(identity["listing_sid"])
        semantic = {
            "security_sid": security_sid,
            "listing_sid": listing_sid if listing_sid in coverage else None,
            "provider_key": "yahoo_yfinance",
            "identifier_type": "acquisition_symbol_hint",
            "identifier_value": value,
            "valid_from": None,
            "valid_to": None,
            "evidence_object_hash": evidence_object_hash,
            "temporal_claim": "none_request_hint_only",
        }
        fingerprint = sha256_hexdigest(semantic)
        rows.append(
            {
                "identifier_interval_id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"MigratoryBird-v0.24:identifier-hint:{fingerprint}",
                ),
                "security_sid": uuid.UUID(security_sid),
                "listing_sid": (
                    uuid.UUID(listing_sid) if listing_sid in coverage else None
                ),
                "provider_key": "yahoo_yfinance",
                "identifier_type": "acquisition_symbol_hint",
                "identifier_value": value,
                "valid_from": None,
                "valid_to": None,
                "evidence_fingerprint": fingerprint,
            }
        )
    return rows


def _insert_identical_rows(
    connection: Connection,
    table: Table,
    primary_keys: tuple[str, ...],
    rows: list[dict[str, Any]],
) -> None:
    if not rows:
        return
    existing = {
        tuple(item[key] for key in primary_keys): item
        for item in connection.execute(select(table)).mappings()
    }
    missing: list[dict[str, Any]] = []
    for row in rows:
        key = tuple(row[name] for name in primary_keys)
        observed = existing.get(key)
        if observed is None:
            missing.append(row)
            continue
        if any(observed[name] != value for name, value in row.items()):
            raise ValueError(f"Existing {table.fullname} identity differs: {key}")
    if missing:
        connection.execute(insert(table), missing)


def _membership_intervals(
    events: pd.DataFrame,
    extracted_at: datetime,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for security_sid, group in events.groupby("security_sid", sort=True):
        start = None
        source_fingerprints: list[str] = []
        for item in group.sort_values(["effective_session", "legacy_event_id"]).to_dict(
            orient="records"
        ):
            event_type = str(item["event_type"])
            effective = pd.Timestamp(item["effective_session"]).date()
            source_fingerprint = str(item["source_row_sha256"])
            if event_type in {"seed", "add"}:
                if start is not None:
                    raise ValueError(f"Membership has overlapping add/seed: {security_sid}")
                start = effective
                source_fingerprints = [source_fingerprint]
            elif event_type == "remove":
                if start is None:
                    raise ValueError(f"Membership remove has no active interval: {security_sid}")
                source_fingerprints.append(source_fingerprint)
                rows.append(
                    _membership_row(
                        security_sid,
                        start,
                        effective,
                        extracted_at,
                        source_fingerprints,
                    )
                )
                start = None
                source_fingerprints = []
            else:
                raise ValueError(f"Unknown membership event type: {event_type}")
        if start is not None:
            rows.append(
                _membership_row(
                    security_sid,
                    start,
                    None,
                    extracted_at,
                    source_fingerprints,
                )
            )
    return rows


def _membership_row(
    security_sid: str,
    effective_from: Any,
    effective_to: Any,
    extracted_at: datetime,
    fingerprints: list[str],
) -> dict[str, Any]:
    return {
        "security_sid": uuid.UUID(str(security_sid)),
        "effective_from": effective_from,
        "effective_to": effective_to,
        "known_at": extracted_at,
        "knowledge_class": "evidence_backed_reconstruction",
        "source_fingerprint": sha256_hexdigest(tuple(fingerprints)),
    }


def _lifecycle_rows(
    frame: pd.DataFrame,
    extracted_at: datetime,
    import_snapshot_id: uuid.UUID,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in frame.to_dict(orient="records"):
        if not bool(item["resolved_in_dataset"]):
            continue
        event_document = json.loads(item["event_document"])
        rows.append(
            {
                "lifecycle_event_id": uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"MigratoryBird-v0.24:lifecycle:{import_snapshot_id}:{item['legacy_event_id']}",
                ),
                "lifecycle_revision_id": import_snapshot_id,
                "security_sid": uuid.UUID(str(item["security_sid"])),
                "event_type": str(item["event_type"]),
                "known_at": extracted_at,
                "effective_session": pd.Timestamp(item["effective_session"]).date(),
                "last_trading_session": _date_or_none(item["last_trading_session"]),
                "settlement_session": _date_or_none(item["settlement_session"]),
                "settlement_document": event_document,
                "evidence_fingerprint": str(item["event_fingerprint"]),
            }
        )
    return rows


def _listing_coverage(
    root: Path,
    objects: dict[tuple[str, str], dict[str, Any]],
) -> dict[str, tuple[Any, Any]]:
    coverage: dict[str, tuple[Any, Any]] = {}
    for (role, _partition), document in objects.items():
        if role != "market_daily_legacy_evidence":
            continue
        frame = _load_object(root, document, columns=["listing_sid", "session_date"])
        for listing_sid, group in frame.groupby("listing_sid"):
            first = pd.Timestamp(group["session_date"].min()).date()
            last = pd.Timestamp(group["session_date"].max()).date()
            previous = coverage.get(str(listing_sid))
            coverage[str(listing_sid)] = (
                first if previous is None else min(first, previous[0]),
                last if previous is None else max(last, previous[1]),
            )
    return coverage


def _load_object(
    root: Path,
    document: dict[str, Any],
    *,
    columns: list[str] | None = None,
) -> pd.DataFrame:
    path = root / document["object_uri"]
    _verify_file(path, document["content_hash"], int(document["byte_count"]))
    frame = pd.read_parquet(path, columns=columns)
    if len(frame) != int(document["row_count"]):
        raise ValueError(f"Qualified import object row count differs: {path}")
    return frame


def _verify_file(path: Path, expected_hash: str, expected_bytes: int) -> None:
    if not path.is_file() or path.stat().st_size != expected_bytes:
        raise ValueError(f"Qualified import object size differs: {path}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected_hash:
        raise ValueError(f"Qualified import object hash differs: {path}")


def _date_or_none(value: Any) -> Any:
    return None if value is None or pd.isna(value) else pd.Timestamp(value).date()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--qualified-import", type=Path, required=True)
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
