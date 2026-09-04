from __future__ import annotations

import json
import math
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import cast

import pandas as pd
from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.catalog.asset_repository import (
    ResearchAssetCollection,
    ResearchAssetMember,
)
from style_rotation.catalog.historical_universe import (
    HistoricalMembershipSnapshot,
    HistoricalSp500UniversePublication,
    HistoricalSp500UniversePublicationService,
    HistoricalSp500UniverseSpec,
    MembershipSecurityMapping,
)
from style_rotation.core.canonical import canonical_json, sha256_hexdigest
from style_rotation.data.calendar import CalendarPublicationService, XNYSCalendarGenerator
from style_rotation.data.dataset_gate import (
    DatasetGateAssessmentPublication,
    DatasetGateAssessmentService,
    DatasetGateAssessmentSpec,
    DatasetGateEvidenceRef,
    DatasetGateFinding,
)
from style_rotation.data.refresh.raw_snapshot import DailyRawSnapshotPublication
from style_rotation.data.revision.contracts import DatasetRevisionManifest
from style_rotation.data.revision.identity import (
    resolve_active_listing_sids,
    resolve_relational_asset_ids,
)
from style_rotation.data.revision.publication import DatasetRevisionPublication
from style_rotation.data.revision.quality import RevisionQualityReport
from style_rotation.data.seed_import import (
    ExternalImportManifestPublication,
    ExternalImportManifestService,
    ExternalImportManifestSpec,
    ExternalImportObjectSpec,
)
from style_rotation.lineage.service import ArtifactService, DependencyInput

_PRICE_SEMANTICS = (
    "raw_ohlc__split_normalized_volume__audited_total_return_adjusted_ohlc__"
    "provider_adjclose_reconciliation_only_v023"
)
_EXACT20_ASSESSED_COVERAGE_START = date(2004, 12, 31)


def _cleaning_version_id(
    *,
    cleaning_definition_id: uuid.UUID,
    implementation_key: str,
    implementation_version: str,
    configuration: dict[str, str],
) -> uuid.UUID:
    fingerprint = sha256_hexdigest(
        {
            "cleaning_definition_id": str(cleaning_definition_id),
            "implementation_key": implementation_key,
            "implementation_version": implementation_version,
            "configuration": configuration,
        }
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, f"bird:cleaning-version:{fingerprint}")


def _consumer_dataset_id(
    *,
    revision_fingerprint: str,
    coverage_end: date,
    external_import_manifest_id: uuid.UUID,
    calendar_version_id: uuid.UUID,
    cleaning_version_id: uuid.UUID,
) -> uuid.UUID:
    fingerprint = sha256_hexdigest(
        {
            "revision_fingerprint": revision_fingerprint,
            "coverage_end": coverage_end.isoformat(),
            "external_import_manifest_id": str(external_import_manifest_id),
            "calendar_version_id": str(calendar_version_id),
            "cleaning_version_id": str(cleaning_version_id),
        }
    )
    return uuid.uuid5(uuid.NAMESPACE_URL, f"bird:consumer-dataset:{fingerprint}")


@dataclass(frozen=True, slots=True)
class Exact20ConsumerMaterialization:
    dataset_publication_id: uuid.UUID
    dataset_artifact_id: uuid.UUID
    quality_report_id: uuid.UUID
    quality_artifact_id: uuid.UUID
    calendar_version_id: uuid.UUID
    universe_membership_ledger_id: uuid.UUID
    universe_history_id: uuid.UUID
    gate: DatasetGateAssessmentPublication


class Exact20ConsumerMaterializationService:
    """Project one logical exact20 revision into the frozen SQL/Gate contract.

    The revision remains the canonical numerical truth.  This is a deterministic,
    as-of-compatible relational projection used by existing research/Product/export
    consumers; it does not clean or recompute prices a second time.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish(
        self,
        *,
        revision: DatasetRevisionPublication,
        manifest: DatasetRevisionManifest,
        frame: pd.DataFrame,
        raw_publications: tuple[DailyRawSnapshotPublication, ...],
        quality: RevisionQualityReport,
        exact20: ResearchAssetCollection,
        created_by: str,
    ) -> Exact20ConsumerMaterialization:
        if quality.revision_fingerprint != manifest.revision_fingerprint:
            raise ValueError("consumer projection Quality does not bind revision")
        if quality.status != "passed":
            raise ValueError("only passed logical Quality can become consumable")
        calendar_id, calendar_artifact = self._calendar(manifest.coverage_end)
        cleaning_id, cleaning_artifact = self._cleaning()
        imported = self._raw_import(manifest, raw_publications, exact20, created_by)
        dataset_id, dataset_artifact = self._dataset(
            revision=revision,
            manifest=manifest,
            frame=frame,
            calendar_id=calendar_id,
            calendar_artifact=calendar_artifact,
            cleaning_id=cleaning_id,
            cleaning_artifact=cleaning_artifact,
            imported=imported,
        )
        quality_id, quality_artifact = self._quality(
            dataset_id=dataset_id,
            dataset_artifact=dataset_artifact,
            calendar_id=calendar_id,
            calendar_artifact=calendar_artifact,
            imported=imported,
            report=quality,
            created_by=created_by,
        )
        universe = self._universe(
            exact20=exact20,
            imported=imported,
            target=manifest.coverage_end,
            created_by=created_by,
        )
        ledger_id = self._ledger_id(universe.universe_history_id)
        gate = self._existing_gate(dataset_id, ledger_id)
        if gate is None:
            version = self._next_version(
                "data.v022_dataset_gate_assessment",
                "gate_key",
                "us_etf_exact20_gate_daily",
            )
            gate = DatasetGateAssessmentService(self._engine).publish(
                DatasetGateAssessmentSpec(
                    dataset_publication_id=dataset_id,
                    universe_membership_ledger_id=ledger_id,
                    gate_key="us_etf_exact20_gate_daily",
                    version_number=version,
                    assessed_coverage_start=_EXACT20_ASSESSED_COVERAGE_START,
                    assessed_coverage_end=manifest.coverage_end,
                    ranking_eligibility="rankable_research",
                    product_eligibility="eligible_with_warnings",
                    evidence=(DatasetGateEvidenceRef(imported.artifact_id, "supporting_evidence"),),
                    findings=(
                        DatasetGateFinding(
                            "historical_membership_retrospective",
                            "membership",
                            "warning",
                            "none",
                            "warning",
                            evidence_artifact_id=imported.artifact_id,
                            details={
                                "universe": "fixed exact20 ETF",
                                "pit_claimed": False,
                            },
                        ),
                        DatasetGateFinding(
                            "retrospective_price_snapshot",
                            "data_provenance",
                            "warning",
                            "none",
                            "warning",
                            evidence_artifact_id=imported.artifact_id,
                            details={
                                "provider": "Yahoo",
                                "usage_scope": "local_research",
                            },
                        ),
                    ),
                    uniform_exclusions=(),
                    created_by=created_by,
                    deterministic_artifact_id=True,
                )
            )
        return Exact20ConsumerMaterialization(
            dataset_id,
            dataset_artifact,
            quality_id,
            quality_artifact,
            calendar_id,
            ledger_id,
            universe.universe_history_id,
            gate,
        )

    def _calendar(self, target: date) -> tuple[uuid.UUID, uuid.UUID]:
        required_end = target + timedelta(days=730)
        with self._engine.connect() as connection:
            existing = (
                connection.execute(
                    text(
                        "SELECT version.calendar_version_id,version.artifact_id FROM "
                        "catalog.calendar_version version JOIN catalog.calendar_definition "
                        "definition USING(calendar_definition_id) JOIN lineage.artifact artifact "
                        "ON artifact.artifact_id=version.artifact_id WHERE "
                        "definition.calendar_key='XNYS' AND version.coverage_start<=:start "
                        "AND version.coverage_end>=:end AND artifact.status='published' "
                        "ORDER BY version.version_number DESC LIMIT 1"
                    ),
                    {"start": date(2004, 12, 31), "end": required_end},
                )
                .mappings()
                .one_or_none()
            )
            version = int(
                connection.scalar(
                    text(
                        "SELECT coalesce(max(version.version_number),0)+1 FROM "
                        "catalog.calendar_version version JOIN catalog.calendar_definition "
                        "definition USING(calendar_definition_id) WHERE "
                        "definition.calendar_key='XNYS'"
                    )
                )
            )
        if existing is not None:
            return existing["calendar_version_id"], existing["artifact_id"]
        published = CalendarPublicationService(self._engine).publish(
            XNYSCalendarGenerator().generate(date(2004, 12, 31), required_end),
            version_number=version,
        )
        with self._engine.connect() as connection:
            calendar_id = connection.scalar(
                text(
                    "SELECT calendar_version_id FROM catalog.calendar_version "
                    "WHERE artifact_id=:artifact"
                ),
                {"artifact": published.artifact_id},
            )
        return cast(uuid.UUID, calendar_id), published.artifact_id

    def _cleaning(self) -> tuple[uuid.UUID, uuid.UUID]:
        implementation_key = "style_rotation.data.refresh.cleaning"
        implementation_version = "v0.23.1"
        configuration = {
            "provider_adj_close": "reconciliation_evidence_only",
            "research_price": "raw_ohlc_plus_cash_actions_total_return_adjusted",
            "fill_policy": "none",
            "corporate_action_revision": "full_local_history_rebuild",
        }
        with self._engine.connect() as connection:
            definition = (
                connection.execute(
                    text(
                        "SELECT definition.cleaning_definition_id,contract.artifact_id FROM "
                        "data.cleaning_definition definition JOIN data.cleaning_version version "
                        "USING(cleaning_definition_id) JOIN data.data_contract_release contract "
                        "USING(data_contract_release_id) WHERE version.cleaning_version_id="
                        "'923ea99b-728c-513d-bd0a-86d9a6150c0f'"
                    )
                )
                .mappings()
                .one()
            )
            existing = (
                connection.execute(
                    text(
                        "SELECT cleaning_version_id,artifact_id FROM data.cleaning_version "
                        "WHERE cleaning_definition_id=:definition AND implementation_key=:key "
                        "AND implementation_version=:version"
                    ),
                    {
                        "definition": definition["cleaning_definition_id"],
                        "key": implementation_key,
                        "version": implementation_version,
                    },
                )
                .mappings()
                .one_or_none()
            )
            next_version = int(
                connection.scalar(
                    text(
                        "SELECT coalesce(max(version_number),0)+1 FROM data.cleaning_version "
                        "WHERE cleaning_definition_id=:definition"
                    ),
                    {"definition": definition["cleaning_definition_id"]},
                )
            )
        if existing is not None:
            return existing["cleaning_version_id"], existing["artifact_id"]
        cleaning_id = _cleaning_version_id(
            cleaning_definition_id=definition["cleaning_definition_id"],
            implementation_key=implementation_key,
            implementation_version=implementation_version,
            configuration=configuration,
        )

        def writer(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    "INSERT INTO data.cleaning_version (cleaning_version_id,"
                    "cleaning_definition_id,artifact_id,version_number,implementation_key,"
                    "implementation_version,configuration) VALUES (:id,:definition,:artifact,"
                    ":number,:key,:version,CAST(:configuration AS jsonb))"
                ),
                {
                    "id": cleaning_id,
                    "definition": definition["cleaning_definition_id"],
                    "artifact": artifact_id,
                    "number": next_version,
                    "key": implementation_key,
                    "version": implementation_version,
                    "configuration": json.dumps(configuration, sort_keys=True),
                },
            )

        publication = ArtifactService(self._engine).publish(
            artifact_type="cleaning_version",
            artifact_key="daily_market_cleaning_v023",
            version_number=next_version,
            semantic_payload=configuration,
            content_payload=configuration,
            dependencies=(DependencyInput(definition["artifact_id"], "data_contract_release", 0),),
            reason="publish audited daily market cleaning semantics",
            draft_writer=writer,
            deterministic_artifact_id=True,
        )
        return cleaning_id, publication.artifact_id

    def _raw_import(
        self,
        manifest: DatasetRevisionManifest,
        raw: tuple[DailyRawSnapshotPublication, ...],
        exact20: ResearchAssetCollection,
        created_by: str,
    ) -> ExternalImportManifestPublication:
        with self._engine.connect() as connection:
            existing = (
                connection.execute(
                    text(
                        "SELECT manifest.external_import_manifest_id,manifest.artifact_id,"
                        "manifest.manifest_fingerprint FROM data.v022_external_import_manifest "
                        "manifest JOIN lineage.artifact artifact ON "
                        "artifact.artifact_id=manifest.artifact_id WHERE "
                        "manifest.manifest_key='us_etf_exact20_daily_raw' AND "
                        "manifest.source_release_key=:release AND artifact.status='published'"
                    ),
                    {"release": manifest.revision_fingerprint},
                )
                .mappings()
                .one_or_none()
            )
            rows = {
                row["refresh_raw_snapshot_id"]: row
                for row in connection.execute(
                    text(
                        "SELECT refresh_raw_snapshot_id,provider_symbol,byte_count,fetched_at,"
                        "as_of_at FROM data.v023_refresh_raw_snapshot WHERE "
                        "refresh_raw_snapshot_id=ANY(:ids)"
                    ),
                    {"ids": [item.snapshot_id for item in raw]},
                ).mappings()
            }
        if existing is not None:
            return ExternalImportManifestPublication(
                external_import_manifest_id=existing["external_import_manifest_id"],
                artifact_id=existing["artifact_id"],
                manifest_fingerprint=str(existing["manifest_fingerprint"]),
                reused=True,
            )
        objects = [
            ExternalImportObjectSpec(
                object_role="provider_raw_response",
                logical_key=f"raw/{rows[item.snapshot_id]['provider_symbol']}.json",
                media_type="application/json",
                content_sha256=item.payload_hash,
                size_bytes=int(rows[item.snapshot_id]["byte_count"]),
                source_uri=f"content://sha256/{item.payload_hash}",
                license_key="yahoo-research-only",
                provenance_status="verified",
                usage_scope="local_research",
                provider_key="yahoo_yfinance",
                metadata={
                    "fetched_at": rows[item.snapshot_id]["fetched_at"].isoformat(),
                    "as_of_at": rows[item.snapshot_id]["as_of_at"].isoformat(),
                },
            )
            for item in raw
        ]
        asset_evidence_key, asset_evidence_payload = _asset_pool_evidence(exact20)
        objects.append(
            ExternalImportObjectSpec(
                object_role="asset_pool_revision",
                logical_key=asset_evidence_key,
                media_type="application/json",
                content_sha256=exact20.fingerprint,
                size_bytes=len(asset_evidence_payload),
                source_uri=f"content://sha256/{exact20.fingerprint}",
                license_key="database-derived-asset-pool-evidence",
                provenance_status="verified",
                usage_scope="local_research",
                metadata={
                    "collection_key": exact20.collection_key,
                    "member_count": len(exact20.members),
                    "record_authority": "activated_database_revisions",
                },
            )
        )
        version = self._next_version(
            "data.v022_external_import_manifest", "manifest_key", "us_etf_exact20_daily_raw"
        )
        return ExternalImportManifestService(self._engine).publish(
            ExternalImportManifestSpec(
                manifest_key="us_etf_exact20_daily_raw",
                version_number=version,
                source_project_key="yahoo_eod_daily_refresh",
                source_release_key=manifest.revision_fingerprint,
                objects=tuple(objects),
                created_by=created_by,
                deterministic_artifact_id=True,
            )
        )

    def _dataset(
        self,
        *,
        revision: DatasetRevisionPublication,
        manifest: DatasetRevisionManifest,
        frame: pd.DataFrame,
        calendar_id: uuid.UUID,
        calendar_artifact: uuid.UUID,
        cleaning_id: uuid.UUID,
        cleaning_artifact: uuid.UUID,
        imported: ExternalImportManifestPublication,
    ) -> tuple[uuid.UUID, uuid.UUID]:
        dataset_id = _consumer_dataset_id(
            revision_fingerprint=manifest.revision_fingerprint,
            coverage_end=manifest.coverage_end,
            external_import_manifest_id=imported.external_import_manifest_id,
            calendar_version_id=calendar_id,
            cleaning_version_id=cleaning_id,
        )
        panel = frame.reset_index().copy()
        panel["session_date"] = pd.to_datetime(panel["session_date"]).dt.date
        security_sids = tuple(uuid.UUID(str(item)) for item in panel["security_sid"].unique())
        listing_sids = tuple(uuid.UUID(str(item)) for item in panel["listing_sid"].unique())
        with self._engine.connect() as connection:
            existing = connection.execute(
                text(
                    "SELECT artifact_id FROM data.dataset_publication "
                    "WHERE dataset_publication_id=:id"
                ),
                {"id": dataset_id},
            ).scalar_one_or_none()
            version = self._next_version_in_connection(
                connection, "data.dataset_publication", "dataset_key", manifest.dataset_key
            )
            listing_by_security = resolve_active_listing_sids(
                connection,
                security_sids=security_sids,
                as_of=manifest.coverage_end,
            )
            relational_asset_by_listing = resolve_relational_asset_ids(
                connection, listing_sids=listing_sids
            )
        observed_pairs = {
            (uuid.UUID(str(row.security_sid)), uuid.UUID(str(row.listing_sid)))
            for row in panel[["security_sid", "listing_sid"]]
            .drop_duplicates()
            .itertuples(index=False)
        }
        expected_pairs = set(listing_by_security.items())
        if observed_pairs != expected_pairs:
            raise ValueError("consumer projection does not match active Security/Listing Catalog")
        if existing is not None:
            return dataset_id, cast(uuid.UUID, existing)
        document = {
            "contract_version": "v0.24.market_daily_revision_sql_projection.v1",
            "revision_fingerprint": manifest.revision_fingerprint,
            "coverage_start": manifest.coverage_start.isoformat(),
            "coverage_end": manifest.coverage_end.isoformat(),
            "row_count": len(panel),
            "price_semantics": _PRICE_SEMANTICS,
        }

        def writer(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    "INSERT INTO data.dataset_publication (dataset_publication_id,artifact_id,"
                    "cleaning_version_id,calendar_version_id,dataset_key,version_number,"
                    "dataset_kind,value_kind,coverage_start,coverage_end,row_count) VALUES "
                    "(:id,:artifact,:cleaning,:calendar,:key,:version,'canonical','daily_bar',"
                    ":start,:end,:rows)"
                ),
                {
                    "id": dataset_id,
                    "artifact": artifact_id,
                    "cleaning": cleaning_id,
                    "calendar": calendar_id,
                    "key": manifest.dataset_key,
                    "version": version,
                    "start": manifest.coverage_start,
                    "end": manifest.coverage_end,
                    "rows": len(panel),
                },
            )
            bars: list[dict[str, object]] = []
            for row in panel.itertuples(index=False):
                close_adj = _decimal(row.close_adj)
                bars.append(
                    {
                        "dataset": dataset_id,
                        "asset": relational_asset_by_listing[uuid.UUID(str(row.listing_sid))],
                        "session": row.session_date,
                        "open_raw": _decimal(row.open_provider_split_normalized),
                        "high_raw": _decimal(row.high_provider_split_normalized),
                        "low_raw": _decimal(row.low_provider_split_normalized),
                        "close_raw": _decimal(row.close_provider_split_normalized),
                        "adj_close": close_adj,
                        "open_adj": _decimal(row.open_adj),
                        "high_adj": _decimal(row.high_adj),
                        "low_adj": _decimal(row.low_adj),
                        "close_adj": close_adj,
                        "factor": close_adj / _decimal(row.close_provider_split_normalized),
                        "volume": max(0, int(float(row.volume_provider_split_normalized))),
                    }
                )
            statement = text(
                "INSERT INTO data.daily_bar (dataset_publication_id,asset_id,session_date,"
                "open_raw,high_raw,low_raw,close_raw,adj_close,open_adj,high_adj,low_adj,"
                "close_adj,adjustment_factor,volume_raw) VALUES (:dataset,:asset,:session,"
                ":open_raw,:high_raw,:low_raw,:close_raw,:adj_close,:open_adj,:high_adj,"
                ":low_adj,:close_adj,:factor,:volume)"
            )
            for offset in range(0, len(bars), 5000):
                connection.execute(statement, bars[offset : offset + 5000])
            grouped = panel.groupby(panel["listing_sid"].astype(str), sort=True)
            for listing_sid, rows in grouped:
                start = cast(date, rows["session_date"].min())
                end = cast(date, rows["session_date"].max())
                security_values = tuple(sorted(set(rows["security_sid"].astype(str))))
                if len(security_values) != 1:
                    raise ValueError("Listing coverage maps to multiple Security SIDs")
                security_sid = security_values[0]
                connection.execute(
                    text(
                        "INSERT INTO data.dataset_coverage (dataset_coverage_id,"
                        "dataset_publication_id,asset_id,subject_key,coverage_start,coverage_end,"
                        "observation_count,missing_count) VALUES (:id,:dataset,:asset,:subject,"
                        ":start,:end,:count,0)"
                    ),
                    {
                        "id": uuid.uuid5(dataset_id, f"coverage:{listing_sid}"),
                        "dataset": dataset_id,
                        "asset": relational_asset_by_listing[uuid.UUID(listing_sid)],
                        "subject": security_sid,
                        "start": start,
                        "end": end,
                        "count": len(rows),
                    },
                )
            actions = panel.loc[
                (panel["cash_dividend"].fillna(0) > 0) | (panel["split_ratio"].fillna(0) > 0)
            ]
            if not actions.empty:
                connection.execute(
                    text(
                        "INSERT INTO data.corporate_action (dataset_publication_id,asset_id,"
                        "effective_date,cash_dividend,split_ratio) VALUES (:dataset,:asset,"
                        ":date,:cash,:split)"
                    ),
                    [
                        {
                            "dataset": dataset_id,
                            "asset": relational_asset_by_listing[uuid.UUID(str(row.listing_sid))],
                            "date": row.session_date,
                            "cash": _decimal(row.cash_dividend),
                            "split": _decimal(row.split_ratio),
                        }
                        for row in actions.itertuples(index=False)
                    ],
                )
            capital = panel.loc[panel["capital_gain_distribution"].fillna(0) > 0]
            if not capital.empty:
                connection.execute(
                    text(
                        "INSERT INTO data.v023_capital_gain_distribution "
                        "(dataset_publication_id,asset_id,effective_date,"
                        "capital_gain_distribution,action_contract_version) VALUES "
                        "(:dataset,:asset,:date,:value,'v0.23.daily_market_action.v1')"
                    ),
                    [
                        {
                            "dataset": dataset_id,
                            "asset": relational_asset_by_listing[uuid.UUID(str(row.listing_sid))],
                            "date": row.session_date,
                            "value": _decimal(row.capital_gain_distribution),
                        }
                        for row in capital.itertuples(index=False)
                    ],
                )

        publication = ArtifactService(self._engine).publish(
            artifact_type="dataset_publication",
            artifact_key=manifest.dataset_key,
            version_number=version,
            semantic_payload=document,
            content_payload={
                **document,
                "partition_hashes": [item.payload_hash for item in manifest.partitions],
            },
            dependencies=(
                DependencyInput(revision.artifact_id, "dataset_revision", 0),
                DependencyInput(calendar_artifact, "calendar_version", 1),
                DependencyInput(cleaning_artifact, "cleaning_version", 2),
                DependencyInput(imported.artifact_id, "external_import_manifest", 3),
            ),
            reason="materialize exact logical revision for legacy SQL consumers",
            draft_writer=writer,
            deterministic_artifact_id=True,
        )
        return dataset_id, publication.artifact_id

    def _quality(
        self,
        *,
        dataset_id: uuid.UUID,
        dataset_artifact: uuid.UUID,
        calendar_id: uuid.UUID,
        calendar_artifact: uuid.UUID,
        imported: ExternalImportManifestPublication,
        report: RevisionQualityReport,
        created_by: str,
    ) -> tuple[uuid.UUID, uuid.UUID]:
        key = "us_etf_exact20_daily_quality"
        version = self._next_version("data.v022_security_market_quality_report", "report_key", key)
        document = {
            "contract_version": "v0.23.logical_revision_quality_binding.v1",
            "revision_fingerprint": report.revision_fingerprint,
            "dataset_publication_id": str(dataset_id),
            "dataset_artifact_id": str(dataset_artifact),
            "calendar_version_id": str(calendar_id),
            "external_import_manifest_id": str(imported.external_import_manifest_id),
            "price_semantics": _PRICE_SEMANTICS,
            "status": report.status,
            "warning_count": report.warning_count,
            "blocker_count": report.blocker_count,
            "findings": [asdict(item) for item in report.findings],
        }
        fingerprint = sha256_hexdigest(document)
        report_id = uuid.uuid5(uuid.NAMESPACE_URL, f"bird:v0.23:daily-quality:{fingerprint}")
        with self._engine.connect() as connection:
            existing = connection.execute(
                text(
                    "SELECT artifact_id FROM data.v022_security_market_quality_report "
                    "WHERE security_market_quality_report_id=:id"
                ),
                {"id": report_id},
            ).scalar_one_or_none()
        if existing is not None:
            return report_id, cast(uuid.UUID, existing)

        def writer(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    "INSERT INTO data.v022_security_market_quality_report ("
                    "security_market_quality_report_id,artifact_id,yahoo_ingestion_plan_id,"
                    "yahoo_ingestion_plan_artifact_id,source_dataset_publication_id,"
                    "source_dataset_artifact_id,external_import_manifest_id,"
                    "external_import_manifest_artifact_id,calendar_version_id,calendar_artifact_id,"
                    "report_key,version_number,research_tier,error_count,warning_count,"
                    "unavailable_segment_count,report_document,report_fingerprint,created_by) "
                    "VALUES (:id,:artifact,NULL,NULL,:dataset,:dataset_artifact,:manifest,"
                    ":manifest_artifact,:calendar,:calendar_artifact,:key,:version,"
                    "'rankable_research',0,:warnings,0,CAST(:document AS jsonb),"
                    ":fingerprint,:created)"
                ),
                {
                    "id": report_id,
                    "artifact": artifact_id,
                    "dataset": dataset_id,
                    "dataset_artifact": dataset_artifact,
                    "manifest": imported.external_import_manifest_id,
                    "manifest_artifact": imported.artifact_id,
                    "calendar": calendar_id,
                    "calendar_artifact": calendar_artifact,
                    "key": key,
                    "version": version,
                    "warnings": report.warning_count,
                    "document": json.dumps(document, default=str, sort_keys=True),
                    "fingerprint": fingerprint,
                    "created": created_by,
                },
            )

        publication = ArtifactService(self._engine).publish(
            artifact_type="v022_security_market_quality_report",
            artifact_key=f"v022_security_market_quality_report__{key}",
            version_number=version,
            semantic_payload=document,
            content_payload=document,
            dependencies=(
                DependencyInput(dataset_artifact, "market_dataset", 0),
                DependencyInput(imported.artifact_id, "external_import_manifest", 1),
                DependencyInput(calendar_artifact, "calendar_version", 2),
            ),
            reason="publish logical revision Quality binding",
            draft_writer=writer,
            deterministic_artifact_id=True,
        )
        return report_id, publication.artifact_id

    def _universe(
        self,
        *,
        exact20: ResearchAssetCollection,
        imported: ExternalImportManifestPublication,
        target: date,
        created_by: str,
    ) -> HistoricalSp500UniversePublication:
        with self._engine.connect() as connection:
            existing = (
                connection.execute(
                    text(
                        "SELECT ledger.artifact_id AS ledger_artifact_id,"
                        "methodology.artifact_id AS methodology_artifact_id,"
                        "history.artifact_id AS history_artifact_id,history.universe_history_id,"
                        "ledger.snapshot_count,ledger.event_count FROM "
                        "catalog.v022_universe_membership_ledger ledger JOIN "
                        "catalog.v022_universe_history_ledger_binding binding "
                        "USING(universe_membership_ledger_id) JOIN catalog.universe_history "
                        "history USING(universe_history_id) JOIN catalog.universe_methodology "
                        "methodology USING(universe_methodology_id) JOIN lineage.artifact artifact "
                        "ON artifact.artifact_id=history.artifact_id WHERE "
                        "ledger.universe_key='us_etf_exact20_universe_daily' AND "
                        "ledger.coverage_end=:target AND artifact.status='published' ORDER BY "
                        "ledger.version_number DESC LIMIT 1"
                    ),
                    {"target": target},
                )
                .mappings()
                .one_or_none()
            )
            baseline = (
                connection.execute(
                    text(
                        "SELECT gate.universe_history_id,history.universe_methodology_id,"
                        "ledger.version_number FROM data.v022_dataset_gate_assessment gate "
                        "JOIN data.dataset_publication dataset USING(dataset_publication_id) "
                        "JOIN catalog.universe_history history USING(universe_history_id) "
                        "JOIN catalog.v022_universe_membership_ledger ledger "
                        "USING(universe_membership_ledger_id) WHERE "
                        "dataset.dataset_key='us_etf_daily_market_exact20' ORDER BY "
                        "dataset.version_number DESC LIMIT 1"
                    )
                )
                .mappings()
                .one()
            )
        if existing is not None:
            return HistoricalSp500UniversePublication(
                membership_ledger_artifact_id=existing["ledger_artifact_id"],
                universe_methodology_artifact_id=existing["methodology_artifact_id"],
                universe_history_artifact_id=existing["history_artifact_id"],
                universe_history_id=existing["universe_history_id"],
                snapshot_count=int(existing["snapshot_count"]),
                event_count=int(existing["event_count"]),
                reused=True,
            )
        dates = sorted({_required_listing_start(item) for item in exact20.members})
        snapshots = [
            HistoricalMembershipSnapshot(
                effective_session=value,
                source_row_number=ordinal + 2,
                source_symbols=tuple(
                    item.provider_symbol
                    for item in exact20.members
                    if _required_listing_start(item) <= value
                ),
                reason_code="exact20_actual_listing_lineage",
            )
            for ordinal, value in enumerate(dates)
        ]
        if target > snapshots[-1].effective_session:
            snapshots.append(
                HistoricalMembershipSnapshot(
                    effective_session=target,
                    source_row_number=len(snapshots) + 2,
                    source_symbols=tuple(item.provider_symbol for item in exact20.members),
                    reason_code="exact20_fixed_membership_daily_carry_forward",
                )
            )
        now = datetime.now(UTC)
        return HistoricalSp500UniversePublicationService(self._engine).publish(
            HistoricalSp500UniverseSpec(
                external_import_manifest_artifact_id=imported.artifact_id,
                source_object_logical_key=_asset_pool_evidence(exact20)[0],
                universe_key="us_etf_exact20_universe_daily",
                version_number=self._next_universe_version(),
                methodology_key="us_etf_exact20_universe",
                methodology_version=3,
                research_tier="rankable_research",
                snapshots=tuple(snapshots),
                mappings=tuple(
                    MembershipSecurityMapping(
                        item.provider_symbol,
                        item.security_sid,
                    )
                    for item in exact20.members
                ),
                data_cutoff_at=now,
                published_at=now,
                created_by=created_by,
                deterministic_artifact_id=True,
                reuse_universe_methodology_id=baseline["universe_methodology_id"],
            )
        )

    def _ledger_id(self, history_id: uuid.UUID) -> uuid.UUID:
        with self._engine.connect() as connection:
            return cast(
                uuid.UUID,
                connection.scalar(
                    text(
                        "SELECT universe_membership_ledger_id FROM "
                        "catalog.v022_universe_history_ledger_binding WHERE universe_history_id=:id"
                    ),
                    {"id": history_id},
                ),
            )

    def _existing_gate(
        self, dataset_id: uuid.UUID, ledger_id: uuid.UUID
    ) -> DatasetGateAssessmentPublication | None:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT gate.dataset_gate_assessment_id,gate.artifact_id,"
                        "gate.assessment_fingerprint,gate.ranking_eligibility,"
                        "gate.product_eligibility,gate.warning_count,gate.blocker_count,"
                        "gate.uniform_exclusion_count FROM data.v022_dataset_gate_assessment gate "
                        "JOIN lineage.artifact artifact ON artifact.artifact_id=gate.artifact_id "
                        "WHERE gate.dataset_publication_id=:dataset AND "
                        "gate.universe_membership_ledger_id=:ledger AND "
                        "artifact.status='published' "
                        "ORDER BY gate.version_number DESC LIMIT 1"
                    ),
                    {"dataset": dataset_id, "ledger": ledger_id},
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return None
        return DatasetGateAssessmentPublication(
            dataset_gate_assessment_id=row["dataset_gate_assessment_id"],
            artifact_id=row["artifact_id"],
            assessment_fingerprint=str(row["assessment_fingerprint"]),
            ranking_eligibility=row["ranking_eligibility"],
            product_eligibility=row["product_eligibility"],
            warning_count=int(row["warning_count"]),
            blocker_count=int(row["blocker_count"]),
            uniform_exclusion_count=int(row["uniform_exclusion_count"]),
            reused=True,
        )

    def _next_universe_version(self) -> int:
        with self._engine.connect() as connection:
            return int(
                connection.scalar(
                    text(
                        "SELECT coalesce(max(version_number),3)+1 FROM "
                        "catalog.v022_universe_membership_ledger WHERE "
                        "universe_key='us_etf_exact20_universe_daily'"
                    )
                )
            )

    def _next_version(self, table: str, key_column: str, key: str) -> int:
        with self._engine.connect() as connection:
            return self._next_version_in_connection(connection, table, key_column, key)

    @staticmethod
    def _next_version_in_connection(
        connection: Connection, table: str, key_column: str, key: str
    ) -> int:
        allowed = {
            ("data.dataset_publication", "dataset_key"),
            ("data.v022_external_import_manifest", "manifest_key"),
            ("data.v022_security_market_quality_report", "report_key"),
            ("data.v022_dataset_gate_assessment", "gate_key"),
        }
        if (table, key_column) not in allowed:
            raise ValueError("unsupported version sequence")
        return int(
            connection.scalar(
                text(
                    f"SELECT coalesce(max(version_number),0)+1 FROM {table} WHERE {key_column}=:key"
                ),
                {"key": key},
            )
        )


def _asset_pool_evidence(collection: ResearchAssetCollection) -> tuple[str, bytes]:
    payload = canonical_json(collection.model_dump(mode="json")).encode("utf-8")
    logical_key = f"database/asset-pool/{collection.collection_key}/{collection.fingerprint}.json"
    return logical_key, payload


def _required_listing_start(member: ResearchAssetMember) -> date:
    if member.listing_valid_from is None:
        raise ValueError(f"exact20 Listing start is unknown: {member.provider_symbol}")
    return member.listing_valid_from


def _decimal(value: object) -> Decimal:
    number = float(cast(float, value))
    if not math.isfinite(number):
        return Decimal("0")
    return Decimal(str(number))
