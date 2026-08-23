from __future__ import annotations

import argparse
import hashlib
import json
import uuid
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import Engine, text

from style_rotation.config.settings import get_settings
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.providers.snapshots import YahooYFinanceSnapshotAdapter
from style_rotation.data.service import SourceSnapshotService
from style_rotation.lineage.service import ArtifactService, DependencyInput
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v022.data_seed_import import (
    ExternalImportManifestService,
    ExternalImportManifestSpec,
    ExternalImportObjectSpec,
)
from style_rotation.v023.etf_manifest import load_etf_manifest

START = date(1990, 1, 1)
END_EXCLUSIVE = date(2026, 7, 1)
NASDAQ_LISTED = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_LISTED = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"
YFINANCE_DOCS = "https://ranaroussi.github.io/yfinance/"
YFINANCE_PYPI = "https://pypi.org/project/yfinance/"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Freeze research-only v0.23 ordinary ETF raw candidates"
    )
    parser.add_argument("--created-by", required=True)
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        raise ValueError("Candidate limit must be positive")
    root = Path(__file__).resolve().parents[1]
    manifest = load_etf_manifest(root / "v0.23/manifests/us_common_etf_research_v1.json")
    candidates = tuple(
        item.symbol
        for item in manifest.members
        if item.research_level == "strategy_ready_standard"
        and item.identity_status == "existing_verified"
        and item.symbol not in {"IWF", "IWD", "IWO", "IWN", "SPY"}
    )
    if args.limit is not None:
        candidates = candidates[: args.limit]

    fetched_evidence = _fetch_evidence()
    etf_flags = _nasdaq_etf_flags(
        fetched_evidence[NASDAQ_LISTED]["payload"],
        fetched_evidence[OTHER_LISTED]["payload"],
    )
    admitted = tuple(symbol for symbol in candidates if etf_flags.get(symbol) is True)
    isolated = [
        {"symbol": symbol, "reason": "nasdaq_trader_etf_identity_not_confirmed"}
        for symbol in candidates
        if etf_flags.get(symbol) is not True
    ]

    engine = create_postgres_engine(get_settings().database_url)
    try:
        evidence_id = _publish_evidence(
            engine,
            root / "v0.23/evidence/yfinance_research_usage_scope.v1.json",
            fetched_evidence,
            args.created_by,
        )
        _ensure_v023_series(
            engine,
            root / "v0.23/catalogs/data_contracts.v0.23.0.json",
            evidence_id,
        )
        snapshots = _acquire(engine, admitted)
        batch = _publish_batch(
            engine,
            evidence_id=evidence_id,
            snapshots=snapshots,
            isolated=isolated,
            created_by=args.created_by,
        )
    finally:
        engine.dispose()
    print(
        json.dumps(
            {
                "evidence_artifact_id": str(evidence_id),
                "batch_artifact_id": str(batch.artifact_id),
                "candidate_count": len(candidates),
                "nasdaq_confirmed_count": len(admitted),
                "snapshot_count": len(snapshots),
                "isolated": isolated,
                "snapshots": snapshots,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


def _fetch_evidence() -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    headers = {"User-Agent": "MigratoryBird/0.23 personal-research evidence capture"}
    with httpx.Client(timeout=45, follow_redirects=True, headers=headers) as client:
        for url in (YFINANCE_DOCS, YFINANCE_PYPI, NASDAQ_LISTED, OTHER_LISTED):
            response = client.get(url)
            response.raise_for_status()
            result[url] = {
                "payload": response.content,
                "sha256": hashlib.sha256(response.content).hexdigest(),
                "size_bytes": len(response.content),
                "media_type": response.headers.get("content-type", "application/octet-stream"),
            }
    return result


def _nasdaq_etf_flags(nasdaq: bytes, other: bytes) -> dict[str, bool]:
    flags: dict[str, bool] = {}
    for payload, symbol_column in ((nasdaq, "Symbol"), (other, "ACT Symbol")):
        lines = payload.decode("utf-8-sig").splitlines()
        header = lines[0].split("|")
        for line in lines[1:]:
            values = line.split("|")
            if len(values) != len(header) or values[0].startswith("File Creation Time"):
                continue
            row = dict(zip(header, values, strict=True))
            symbol = row.get(symbol_column, "").replace("-", ".")
            if symbol:
                flags[symbol] = row.get("ETF") == "Y"
    return flags


def _publish_evidence(
    engine: Engine,
    local_path: Path,
    fetched: dict[str, dict[str, Any]],
    created_by: str,
) -> Any:
    local = local_path.read_bytes()
    objects = [
        ExternalImportObjectSpec(
            object_role="research_usage_scope",
            logical_key=local_path.name,
            media_type="application/json",
            content_sha256=hashlib.sha256(local).hexdigest(),
            size_bytes=len(local),
            source_uri=f"content:sha256/{hashlib.sha256(local).hexdigest()}",
            license_key="user_confirmed_personal_research_scope",
            provenance_status="verified",
            usage_scope="local_research",
        )
    ]
    for ordinal, url in enumerate(
        (YFINANCE_DOCS, YFINANCE_PYPI, NASDAQ_LISTED, OTHER_LISTED), start=1
    ):
        item = fetched[url]
        objects.append(
            ExternalImportObjectSpec(
                object_role="provider_or_identity_evidence",
                logical_key=f"network_evidence_{ordinal}",
                media_type=str(item["media_type"]),
                content_sha256=str(item["sha256"]),
                size_bytes=int(item["size_bytes"]),
                source_uri=url,
                license_key="public_research_reference_only",
                provenance_status="verified",
                usage_scope="local_research",
            )
        )
    publication = ExternalImportManifestService(engine).publish(
        ExternalImportManifestSpec(
            manifest_key="v023_etf_research_usage_and_identity_evidence",
            version_number=1,
            source_project_key="migratory_bird",
            source_release_key="2026-08-23",
            objects=tuple(objects),
            created_by=created_by,
        )
    )
    return publication.artifact_id


def _ensure_v023_series(engine: Engine, catalog_path: Path, evidence_id: Any) -> None:
    catalog = DataContractsCatalog.model_validate_json(
        catalog_path.read_text(encoding="utf-8")
    )
    series = catalog.series[0]
    semantic = series.model_dump(mode="json")
    with engine.connect() as connection:
        identity = (
            connection.execute(
                text(
                    """
                    SELECT definition.data_series_definition_id,
                           provider.source_provider_id,
                           release.artifact_id AS release_artifact_id
                      FROM data.data_series_definition definition
                      JOIN data.data_contract_release release
                        ON release.data_contract_release_id=
                           definition.data_contract_release_id
                      JOIN data.source_provider provider
                        ON provider.provider_key=:provider
                     WHERE definition.series_key=:series
                     ORDER BY release.version_number DESC
                     LIMIT 1
                    """
                ),
                {
                    "provider": series.version.provider,
                    "series": series.key,
                },
            )
            .mappings()
            .one_or_none()
        )
    if identity is None:
        raise LookupError("Existing Yahoo provider/ETF series definition was not found")
    version_id = uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"bird:v0.23:data-series:{series.key}:{series.version.version_number}",
    )

    def write(connection: Any, artifact_id: uuid.UUID) -> None:
        connection.execute(
            text(
                """
                INSERT INTO data.data_series_version (
                  data_series_version_id,data_series_definition_id,
                  source_provider_id,artifact_id,version_number,
                  provider_series_key,interval_unit,interval_count,
                  calendar_key,timestamp_semantics,availability_semantics,
                  parser_version,request_template,field_mapping
                ) VALUES (
                  :id,:definition,:provider,:artifact,:version,
                  :provider_series_key,:interval_unit,:interval_count,
                  :calendar_key,:timestamp_semantics,:availability_semantics,
                  :parser_version,CAST(:request_template AS jsonb),
                  CAST(:field_mapping AS jsonb)
                )
                """
            ),
            {
                "id": version_id,
                "definition": identity["data_series_definition_id"],
                "provider": identity["source_provider_id"],
                "artifact": artifact_id,
                "version": series.version.version_number,
                "provider_series_key": series.version.provider_series_key,
                "interval_unit": series.version.interval_unit,
                "interval_count": series.version.interval_count,
                "calendar_key": series.version.calendar_key,
                "timestamp_semantics": series.version.timestamp_semantics,
                "availability_semantics": series.version.availability_semantics,
                "parser_version": series.version.parser_version,
                "request_template": json.dumps(series.version.request_template),
                "field_mapping": json.dumps(series.version.field_mapping),
            },
        )

    ArtifactService(engine).publish(
        artifact_type="data_series_version",
        artifact_key=series.key,
        version_number=series.version.version_number,
        semantic_payload=semantic,
        content_payload=semantic,
        dependencies=(
            DependencyInput(identity["release_artifact_id"], "data_contract_release", 0),
            DependencyInput(evidence_id, "research_usage_evidence", 0),
        ),
        reason="append v0.23 ETF market/action series contract",
        draft_writer=write,
    )


def _acquire(engine: Engine, symbols: tuple[str, ...]) -> list[dict[str, Any]]:
    adapter = YahooYFinanceSnapshotAdapter(timeout_seconds=45)
    service = SourceSnapshotService(engine)
    results: list[dict[str, Any]] = []
    for symbol in symbols:
        fetched = adapter.fetch(symbol, START, END_EXCLUSIVE)
        payload_hash = hashlib.sha256(fetched.payload).hexdigest()
        publication = service.publish(
            fetched.snapshot_input(
                series_key="us_etf_daily_market",
                series_version=2,
                snapshot_key=(
                    f"v023-{symbol.lower()}-{START:%Y%m%d}-{END_EXCLUSIVE:%Y%m%d}-"
                    f"{payload_hash[:16]}"
                ),
            )
        )
        results.append(
            {
                "symbol": symbol,
                "artifact_id": str(publication.artifact_id),
                "payload_sha256": payload_hash,
                "raw_size_bytes": len(fetched.payload),
                "row_count": fetched.response_metadata["row_count"],
                "provider_ticker": fetched.request_parameters["provider_ticker"],
            }
        )
    return results


def _publish_batch(
    engine: Engine,
    *,
    evidence_id: Any,
    snapshots: list[dict[str, Any]],
    isolated: list[dict[str, str]],
    created_by: str,
) -> Any:
    semantic = {
        "contract_version": "v0.23.etf_raw_candidate_batch.v1",
        "usage_scope": "personal_job_search_internal_research_only",
        "start": START.isoformat(),
        "end_exclusive": END_EXCLUSIVE.isoformat(),
        "snapshot_artifact_ids": [item["artifact_id"] for item in snapshots],
        "isolated": isolated,
        "formal_cohort_admitted": False,
        "created_by": created_by,
    }
    dependencies = [DependencyInput(evidence_id, "usage_and_identity_evidence", 0)]
    dependencies.extend(
        DependencyInput(item["artifact_id"], "raw_candidate_snapshot", ordinal)
        for ordinal, item in enumerate(snapshots)
    )
    return ArtifactService(engine).publish(
        artifact_type="v023_etf_raw_candidate_batch",
        artifact_key="v023_etf_raw_candidates_1990_20260630",
        version_number=1,
        semantic_payload=semantic,
        content_payload={**semantic, "snapshots": snapshots},
        dependencies=tuple(dependencies),
        reason="freeze research-only ordinary ETF raw candidates",
    )


if __name__ == "__main__":
    raise SystemExit(main())
