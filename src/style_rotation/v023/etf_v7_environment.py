from __future__ import annotations

import hashlib
import json
import uuid
import zlib
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.catalog.historical_universe import (
    HistoricalMembershipSnapshot,
    HistoricalSp500UniversePublicationService,
    HistoricalSp500UniverseSpec,
    MembershipSecurityMapping,
)
from style_rotation.catalog.versioning import semantic_version_number
from style_rotation.data.canonical import (
    CanonicalAction,
    CanonicalBar,
    SnapshotDocument,
    parse_market_snapshots,
)
from style_rotation.data.dataset_gate import (
    DatasetGateAssessmentService,
    DatasetGateAssessmentSpec,
    DatasetGateEvidenceRef,
    DatasetGateFinding,
)
from style_rotation.data.seed_import import (
    ExternalImportManifestService,
    ExternalImportManifestSpec,
    ExternalImportObjectSpec,
    SourceSnapshotSecuritySubjectService,
)
from style_rotation.experiment.evaluation_cohort import (
    EvaluationCohortPublicationService,
    EvaluationCohortSpec,
)
from style_rotation.lineage.service import ArtifactService, DependencyInput
from style_rotation.v022.cohort_runtime_contract import CohortRuntimeContractService
from style_rotation.v022.green_baseline_quality import (
    GreenBaselineQualitySpec,
    publish_green_baseline_quality,
)
from style_rotation.v022.market_data_closure import MarketDataClosureAuditor
from style_rotation.v022.market_reconciliation import _RawBar, rebuild_back_adjusted_bars
from style_rotation.v023.etf_environment import (
    EVALUATION_END,
    EVALUATION_START,
    WARMUP_START,
)

DATASET_KEY = "us_etf_daily_market_v023_24_v2"
QUALITY_KEY = f"{DATASET_KEY}__quality"
UNIVERSE_KEY = "us_common_etf_evidence_backed_20_v2"
METHODOLOGY_KEY = "us_common_etf_evidence_backed_fixed"
GATE_KEY = "etf_common_v023_20_research_v3"
REGISTRY_KEY = "v022_sp500_asset_registry"
REGISTRY_VERSION = "0.23.3"
OLD_DATASET_KEY = "us_etf_daily_market_frozen_v6_baseline"
OLD_SYMBOLS = ("IWF", "IWD", "IWO", "IWN", "SPY")


@dataclass(frozen=True, slots=True)
class EtfV7Publication:
    issuer_evidence_artifact_id: uuid.UUID
    identity_artifact_id: uuid.UUID
    dataset_publication_id: uuid.UUID
    quality_report_id: uuid.UUID
    gate_id: uuid.UUID
    universe_history_id: uuid.UUID
    weekly_cohort_id: uuid.UUID
    monthly_cohort_id: uuid.UUID
    weekly_runtime_id: uuid.UUID
    monthly_runtime_id: uuid.UUID
    registry_release_id: uuid.UUID
    member_count: int
    isolated_symbols: tuple[str, ...]
    weekly_closure_passed: bool
    monthly_closure_passed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class EtfV7EnvironmentService:
    def __init__(self, engine: Engine, *, project_root: Path) -> None:
        self._engine = engine
        self._root = project_root.resolve()

    def publish(self, *, created_by: str) -> EtfV7Publication:
        if not created_by.strip():
            raise ValueError("ETF v7 publisher is required")
        issuer_path = self._root / "v0.23/evidence/etf_issuer_product_pages.20260823.json"
        issuer_document = json.loads(issuer_path.read_text(encoding="utf-8"))
        new_symbols = tuple(item["symbol"] for item in issuer_document["members"])
        if len(new_symbols) != 19 or len(new_symbols) != len(set(new_symbols)):
            raise ValueError("ETF v7 requires exactly 19 issuer-confirmed additions")
        names = self._catalog_names(new_symbols)
        raw_evidence_id, raw_batch_id, snapshots = self._raw_inputs(new_symbols)
        issuer_evidence_id = self._publish_issuer_evidence(
            issuer_path, issuer_document, created_by
        )
        identities, identity_artifact_id = self._publish_identities(
            new_symbols,
            names,
            raw_evidence_id,
            issuer_evidence_id,
            created_by,
        )
        self._bind_snapshot_subjects(identities, snapshots)
        cleaning_id, cleaning_artifact_id = self._publish_cleaning_v3(
            raw_evidence_id, issuer_evidence_id
        )
        dataset_id = self._publish_dataset(
            identities,
            snapshots,
            raw_batch_id,
            issuer_evidence_id,
            cleaning_id,
            cleaning_artifact_id,
            created_by,
        )
        calendar_id = self._dataset_calendar(dataset_id)
        quality = publish_green_baseline_quality(
            self._engine,
            GreenBaselineQualitySpec(
                dataset_publication_id=dataset_id,
                calendar_version_id=calendar_id,
                exclusion_policy_path=(
                    self._root / "v0.23/policies/etf_v6_exclusion_policy.v1.json"
                ),
                report_key=QUALITY_KEY,
                version_number=1,
                created_by=created_by,
                price_semantics=(
                    "split_normalized_ohlcv_dividends_capital_gains_"
                    "backward_total_return_v3"
                ),
            ),
        )
        if quality.error_count != 0:
            raise ValueError("ETF v7 Quality Report contains hard errors")
        quality_id = uuid.UUID(quality.quality_report_id)
        all_identities = self._all_identities(identities)
        formal_identities, isolated_symbols = self._formal_identities(
            all_identities, dataset_id, quality_id, calendar_id
        )
        if len(formal_identities) < 20:
            raise ValueError("ETF formal Cohort requires at least 20 fully eligible members")
        universe = HistoricalSp500UniversePublicationService(self._engine).publish(
            HistoricalSp500UniverseSpec(
                external_import_manifest_artifact_id=issuer_evidence_id,
                source_object_logical_key=issuer_path.name,
                universe_key=UNIVERSE_KEY,
                version_number=2,
                methodology_key=METHODOLOGY_KEY,
                methodology_version=1,
                research_tier="rankable_research",
                snapshots=(
                    HistoricalMembershipSnapshot(
                        WARMUP_START,
                        2,
                        tuple(formal_identities),
                        evidence_status="confirmed",
                        reason_code="fixed_evidence_backed_common_etf",
                    ),
                    HistoricalMembershipSnapshot(
                        EVALUATION_END,
                        3,
                        tuple(formal_identities),
                        evidence_status="confirmed",
                        reason_code="fixed_evidence_backed_common_etf_reaffirmed",
                    ),
                ),
                mappings=tuple(
                    MembershipSecurityMapping(symbol, security_id)
                    for symbol, security_id in formal_identities.items()
                ),
                data_cutoff_at=datetime(2026, 8, 23, tzinfo=UTC),
                published_at=datetime(2026, 8, 23, tzinfo=UTC),
                created_by=created_by,
            )
        )
        gate = DatasetGateAssessmentService(self._engine).publish(
            DatasetGateAssessmentSpec(
                dataset_publication_id=dataset_id,
                universe_membership_ledger_id=self._ledger(universe.universe_history_id),
                gate_key=GATE_KEY,
                version_number=3,
                assessed_coverage_start=WARMUP_START,
                assessed_coverage_end=EVALUATION_END,
                ranking_eligibility="rankable_research",
                product_eligibility="eligible_with_warnings",
                evidence=(
                    DatasetGateEvidenceRef(raw_evidence_id, "supporting_evidence"),
                    DatasetGateEvidenceRef(issuer_evidence_id, "supporting_evidence"),
                ),
                findings=(
                    DatasetGateFinding(
                        "retrospective_price_snapshot",
                        "data_provenance",
                        "warning",
                        "none",
                        "warning",
                        evidence_artifact_id=raw_evidence_id,
                    ),
                    DatasetGateFinding(
                        "historical_membership_retrospective",
                        "membership",
                        "warning",
                        "none",
                        "warning",
                        evidence_artifact_id=issuer_evidence_id,
                    ),
                    DatasetGateFinding(
                        "spy_candidate_benchmark_overlap_disclosed",
                        "benchmark_calendar",
                        "notice",
                        "none",
                        "none",
                        evidence_artifact_id=issuer_evidence_id,
                    ),
                    DatasetGateFinding(
                        "quality_isolated_assets_excluded_from_formal_cohort",
                        "membership",
                        "warning",
                        "none",
                        "warning",
                        evidence_artifact_id=raw_evidence_id,
                        details={"isolated_symbols": list(isolated_symbols)},
                    ),
                ),
                uniform_exclusions=(),
                created_by=created_by,
            )
        )
        cohorts = self._publish_cohorts(
            universe.universe_history_id,
            dataset_id,
            quality_id,
            calendar_id,
            created_by,
        )
        runtime = CohortRuntimeContractService(self._engine)
        weekly_runtime = runtime.publish(
            evaluation_cohort_version_id=cohorts["weekly"],
            dataset_gate_assessment_id=gate.dataset_gate_assessment_id,
            created_by=created_by,
        )
        monthly_runtime = runtime.publish(
            evaluation_cohort_version_id=cohorts["monthly"],
            dataset_gate_assessment_id=gate.dataset_gate_assessment_id,
            created_by=created_by,
        )
        auditor = MarketDataClosureAuditor(self._engine)
        weekly_closure = auditor.audit(
            dataset_publication_id=dataset_id,
            evaluation_cohort_version_id=cohorts["weekly"],
        )
        monthly_closure = auditor.audit(
            dataset_publication_id=dataset_id,
            evaluation_cohort_version_id=cohorts["monthly"],
        )
        if not weekly_closure.passed or not monthly_closure.passed:
            raise ValueError("ETF v7 market-data closure failed")
        registry_id = self._publish_registry(
            identities,
            frozenset(formal_identities.values()),
            identity_artifact_id,
            self._dataset_artifact(dataset_id),
            gate.artifact_id,
            weekly_runtime.artifact_id,
            monthly_runtime.artifact_id,
            created_by,
        )
        return EtfV7Publication(
            issuer_evidence_id,
            identity_artifact_id,
            dataset_id,
            quality_id,
            gate.dataset_gate_assessment_id,
            universe.universe_history_id,
            cohorts["weekly"],
            cohorts["monthly"],
            weekly_runtime.evaluation_cohort_runtime_contract_id,
            monthly_runtime.evaluation_cohort_runtime_contract_id,
            registry_id,
            len(formal_identities),
            isolated_symbols,
            weekly_closure.passed,
            monthly_closure.passed,
        )

    def _catalog_names(self, symbols: tuple[str, ...]) -> dict[str, str]:
        document = json.loads(
            (self._root / "v0.21/catalogs/assets.v0.21.1.json").read_text(
                encoding="utf-8"
            )
        )
        result = {
            item["symbol"]: item["name"]
            for item in document["securities"]
            if item.get("symbol") in symbols
        }
        if set(result) != set(symbols):
            raise ValueError("Issuer-confirmed ETF is absent from the frozen v0.21 catalog")
        return result

    def _raw_inputs(
        self, symbols: tuple[str, ...]
    ) -> tuple[uuid.UUID, uuid.UUID, dict[str, dict[str, Any]]]:
        with self._engine.connect() as connection:
            batch = connection.execute(
                text(
                    """
                    SELECT artifact.artifact_id,
                           evidence.depends_on_artifact_id AS evidence_artifact_id
                      FROM lineage.artifact artifact
                      JOIN lineage.artifact_dependency evidence
                        ON evidence.artifact_id=artifact.artifact_id
                       AND evidence.role='usage_and_identity_evidence'
                     WHERE artifact.artifact_type='v023_etf_raw_candidate_batch'
                       AND artifact.artifact_key='v023_etf_raw_candidates_1990_20260630'
                       AND artifact.status='published'
                    """
                )
            ).mappings().one()
            rows = connection.execute(
                text(
                    """
                    SELECT snapshot.artifact_id,snapshot.source_snapshot_id,
                           snapshot.snapshot_key,snapshot.compressed_payload,
                           snapshot.request_parameters,snapshot.payload_hash
                      FROM lineage.artifact_dependency dependency
                      JOIN data.source_snapshot snapshot
                        ON snapshot.artifact_id=dependency.depends_on_artifact_id
                     WHERE dependency.artifact_id=:batch
                       AND dependency.role='raw_candidate_snapshot'
                    """
                ),
                {"batch": batch["artifact_id"]},
            ).mappings().all()
        by_symbol: dict[str, dict[str, Any]] = {}
        for row in rows:
            parameters = cast(dict[str, Any], row["request_parameters"])
            symbol = str(parameters["tickers"])
            by_symbol[symbol] = dict(row)
        if not set(symbols).issubset(by_symbol):
            raise ValueError("ETF v7 issuer-confirmed member lacks a frozen Raw Snapshot")
        return (
            cast(uuid.UUID, batch["evidence_artifact_id"]),
            cast(uuid.UUID, batch["artifact_id"]),
            {symbol: by_symbol[symbol] for symbol in symbols},
        )

    def _publish_issuer_evidence(
        self, path: Path, document: dict[str, Any], created_by: str
    ) -> uuid.UUID:
        payload = path.read_bytes()
        objects = [
            ExternalImportObjectSpec(
                object_role="issuer_identity_evidence",
                logical_key=path.name,
                media_type="application/json",
                content_sha256=hashlib.sha256(payload).hexdigest(),
                size_bytes=len(payload),
                source_uri=f"content:sha256/{hashlib.sha256(payload).hexdigest()}",
                license_key="public_issuer_research_reference",
                provenance_status="verified",
                usage_scope="local_research",
            )
        ]
        for item in document["members"]:
            objects.append(
                ExternalImportObjectSpec(
                    object_role="issuer_product_page",
                    logical_key=f"issuer_{str(item['symbol']).lower()}",
                    media_type="text/html",
                    content_sha256=item["response_sha256"],
                    size_bytes=1,
                    source_uri=item["url"],
                    license_key="public_issuer_research_reference",
                    provenance_status="verified",
                    usage_scope="local_research",
                    metadata={"symbol": item["symbol"], "title": item["title"]},
                )
            )
        publication = ExternalImportManifestService(self._engine).publish(
            ExternalImportManifestSpec(
                manifest_key="v023_etf_issuer_product_page_evidence",
                version_number=1,
                source_project_key="migratory_bird",
                source_release_key="2026-08-23",
                objects=tuple(objects),
                created_by=created_by,
            )
        )
        return publication.artifact_id

    def _publish_identities(
        self,
        symbols: tuple[str, ...],
        names: dict[str, str],
        raw_evidence_id: uuid.UUID,
        issuer_evidence_id: uuid.UUID,
        created_by: str,
    ) -> tuple[dict[str, tuple[uuid.UUID, uuid.UUID, uuid.UUID]], uuid.UUID]:
        release_id = uuid.uuid5(uuid.NAMESPACE_URL, "bird:v0.23:etf-identity:20260823")
        identities = {
            symbol: (
                uuid.uuid5(release_id, f"asset:{symbol}"),
                uuid.uuid5(release_id, f"security:{symbol}"),
                uuid.uuid5(release_id, f"yahoo:{symbol}"),
            )
            for symbol in symbols
        }
        document = {
            "contract_version": "v0.23.etf_security_identity.v1",
            "usage_scope": "personal_job_search_internal_research_only",
            "members": [
                {"symbol": symbol, "name": names[symbol]} for symbol in symbols
            ],
            "created_by": created_by,
        }

        def write(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    "INSERT INTO catalog.master_data_release "
                    "(master_data_release_id,artifact_id,release_key,version_number,as_of_date) "
                    "VALUES (:id,:artifact,'v023_etf_identity',1,:as_of)"
                ),
                {"id": release_id, "artifact": artifact_id, "as_of": EVALUATION_END},
            )
            for symbol, (asset_id, security_id, yahoo_id) in identities.items():
                connection.execute(
                    text(
                        "INSERT INTO catalog.asset "
                        "(asset_id,master_data_release_id,asset_key,name,asset_type,status) "
                        "VALUES (:asset,:release,:key,:name,'etf','active')"
                    ),
                    {
                        "asset": asset_id,
                        "release": release_id,
                        "key": symbol.lower(),
                        "name": names[symbol],
                    },
                )
                connection.execute(
                    text(
                        "INSERT INTO catalog.asset_identifier "
                        "(asset_identifier_id,master_data_release_id,asset_id,"
                        "identifier_type,identifier_value) "
                        "VALUES (:id,:release,:asset,'internal_key',:value)"
                    ),
                    {
                        "id": uuid.uuid5(release_id, f"asset-id:{symbol}"),
                        "release": release_id,
                        "asset": asset_id,
                        "value": symbol.lower(),
                    },
                )
                connection.execute(
                    text(
                        "INSERT INTO catalog.security "
                        "(security_id,legacy_asset_id,security_key,name,instrument_type,"
                        "currency,status) VALUES "
                        "(:security,:asset,:key,:name,'ETF','USD','active')"
                    ),
                    {
                        "security": security_id,
                        "asset": asset_id,
                        "key": f"us_etf:{symbol.lower()}",
                        "name": names[symbol],
                    },
                )
                for scope, kind, identifier_id in (
                    ("catalog", "symbol", uuid.uuid5(release_id, f"catalog:{symbol}")),
                    ("nasdaq_trader", "symbol", uuid.uuid5(release_id, f"nasdaq:{symbol}")),
                    ("yahoo_yfinance", "provider_symbol", yahoo_id),
                ):
                    connection.execute(
                        text(
                            "INSERT INTO catalog.security_identifier "
                            "(security_identifier_id,security_id,provider_scope,"
                            "identifier_type,identifier_value) "
                            "VALUES (:id,:security,:scope,:kind,:symbol)"
                        ),
                        {
                            "id": identifier_id,
                            "security": security_id,
                            "scope": scope,
                            "kind": kind,
                            "symbol": symbol,
                        },
                    )

        publication = ArtifactService(self._engine).publish(
            artifact_type="catalog_master_data_release",
            artifact_key="v023_etf_identity",
            version_number=1,
            semantic_payload=document,
            content_payload=document,
            dependencies=(
                DependencyInput(raw_evidence_id, "nasdaq_identity_evidence", 0),
                DependencyInput(issuer_evidence_id, "issuer_identity_evidence", 1),
            ),
            reason="publish v0.23 evidence-backed ETF identities",
            draft_writer=write,
        )
        return identities, publication.artifact_id

    def _bind_snapshot_subjects(
        self,
        identities: dict[str, tuple[uuid.UUID, uuid.UUID, uuid.UUID]],
        snapshots: dict[str, dict[str, Any]],
    ) -> None:
        service = SourceSnapshotSecuritySubjectService(self._engine)
        for symbol, (_, security_id, yahoo_id) in identities.items():
            service.bind(
                source_snapshot_id=snapshots[symbol]["source_snapshot_id"],
                security_id=security_id,
                security_identifier_id=yahoo_id,
                fetch_status="fetched",
            )

    def _publish_cleaning_v3(
        self, raw_evidence_id: uuid.UUID, issuer_evidence_id: uuid.UUID
    ) -> tuple[uuid.UUID, uuid.UUID]:
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT definition.cleaning_definition_id,release.artifact_id
                      FROM data.cleaning_definition definition
                      JOIN data.data_contract_release release
                        ON release.data_contract_release_id=
                           definition.data_contract_release_id
                     WHERE definition.cleaning_key='adjusted_ohlc'
                     ORDER BY release.version_number DESC LIMIT 1
                    """
                )
            ).mappings().one()
        cleaning_id = uuid.uuid5(
            uuid.NAMESPACE_URL, "bird:v0.23:cleaning:etf-total-return-v3"
        )
        document = {
            "contract_version": "v0.23.etf_total_return_cleaning.v1",
            "implementation_key": "style_rotation.v023.etf_total_return_with_capital_gains",
            "implementation_version": "3",
            "raw_ohlcv_semantics": "split_normalized_provider_ohlcv",
            "distribution_components": ["cash_dividend", "capital_gain_distribution"],
            "repair": False,
        }

        def write(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    """
                    INSERT INTO data.cleaning_version (
                      cleaning_version_id,cleaning_definition_id,artifact_id,
                      version_number,implementation_key,implementation_version,configuration
                    ) VALUES (
                      :id,:definition,:artifact,3,:key,'3',CAST(:configuration AS jsonb)
                    )
                    """
                ),
                {
                    "id": cleaning_id,
                    "definition": row["cleaning_definition_id"],
                    "artifact": artifact_id,
                    "key": document["implementation_key"],
                    "configuration": json.dumps(document),
                },
            )

        publication = ArtifactService(self._engine).publish(
            artifact_type="cleaning_version",
            artifact_key="adjusted_ohlc",
            version_number=3,
            semantic_payload=document,
            content_payload=document,
            dependencies=(
                DependencyInput(row["artifact_id"], "data_contract_release", 0),
                DependencyInput(raw_evidence_id, "raw_action_contract", 1),
                DependencyInput(issuer_evidence_id, "identity_evidence", 2),
            ),
            reason="append ETF Capital Gains total-return cleaning v3",
            draft_writer=write,
        )
        return cleaning_id, publication.artifact_id

    def _publish_dataset(
        self,
        identities: dict[str, tuple[uuid.UUID, uuid.UUID, uuid.UUID]],
        snapshots: dict[str, dict[str, Any]],
        raw_batch_id: uuid.UUID,
        issuer_evidence_id: uuid.UUID,
        cleaning_id: uuid.UUID,
        cleaning_artifact_id: uuid.UUID,
        created_by: str,
    ) -> uuid.UUID:
        with self._engine.connect() as connection:
            old = connection.execute(
                text(
                    "SELECT * FROM data.dataset_publication "
                    "WHERE dataset_key=:key AND version_number=1"
                ),
                {"key": OLD_DATASET_KEY},
            ).mappings().one()
            calendar_artifact_id = connection.scalar(
                text(
                    "SELECT artifact_id FROM catalog.calendar_version "
                    "WHERE calendar_version_id=:calendar"
                ),
                {"calendar": old["calendar_version_id"]},
            )
            sessions = frozenset(
                cast(date, item)
                for item in connection.scalars(
                    text(
                        "SELECT session_date FROM catalog.calendar_session "
                        "WHERE calendar_version_id=:calendar AND session_date<=:end"
                    ),
                    {"calendar": old["calendar_version_id"], "end": EVALUATION_END},
                )
            )
            old_rows = connection.execute(
                text(
                    """
                    SELECT security.security_id,bar.*
                      FROM data.daily_bar bar
                      JOIN catalog.security security
                        ON security.legacy_asset_id=bar.asset_id
                     WHERE bar.dataset_publication_id=:dataset
                    """
                ),
                {"dataset": old["dataset_publication_id"]},
            ).mappings().all()
            old_actions = connection.execute(
                text(
                    """
                    SELECT security.security_id,action.*
                      FROM data.corporate_action action
                      JOIN catalog.security security
                        ON security.legacy_asset_id=action.asset_id
                     WHERE action.dataset_publication_id=:dataset
                    """
                ),
                {"dataset": old["dataset_publication_id"]},
            ).mappings().all()
            old_import_artifact_id = connection.scalar(
                text(
                    "SELECT depends_on_artifact_id FROM lineage.artifact_dependency "
                    "WHERE artifact_id=:artifact AND role='external_import_manifest'"
                ),
                {"artifact": old["artifact_id"]},
            )
            if old_import_artifact_id is None:
                raise ValueError("Legacy ETF v6 Dataset lacks its frozen import proof")
        documents = tuple(
            SnapshotDocument(symbol, zlib.decompress(snapshots[symbol]["compressed_payload"]))
            for symbol in identities
        )
        parsed = parse_market_snapshots(
            documents, sessions, required_symbols=tuple(identities)
        )
        hard_errors = [item for item in parsed.issues if item.severity == "error"]
        if hard_errors:
            raise ValueError(f"ETF v7 Raw parser found {len(hard_errors)} hard errors")
        raw_bars: list[_RawBar] = []
        actions: list[CanonicalAction] = []
        provider_adj: dict[tuple[uuid.UUID, date], Decimal] = {}
        assets: dict[uuid.UUID, uuid.UUID] = {}
        for symbol, (asset_id, security_id, _) in identities.items():
            assets[security_id] = asset_id
            for bar in (item for item in parsed.bars if item.symbol == symbol):
                raw_bars.append(
                    _RawBar(
                        security_id,
                        asset_id,
                        bar.session_date,
                        bar.open_raw,
                        bar.high_raw,
                        bar.low_raw,
                        bar.close_raw,
                        bar.volume_raw,
                        bar.adj_close,
                    )
                )
                provider_adj[(security_id, bar.session_date)] = bar.adj_close
            actions.extend(
                CanonicalAction(
                    str(security_id),
                    item.effective_date,
                    item.cash_dividend,
                    item.split_ratio,
                    item.capital_gain_distribution,
                )
                for item in parsed.actions
                if item.symbol == symbol
            )
        for row in old_rows:
            security_id = cast(uuid.UUID, row["security_id"])
            asset_id = cast(uuid.UUID, row["asset_id"])
            assets[security_id] = asset_id
            raw_bars.append(
                _RawBar(
                    security_id,
                    asset_id,
                    cast(date, row["session_date"]),
                    cast(Decimal, row["open_raw"]),
                    cast(Decimal, row["high_raw"]),
                    cast(Decimal, row["low_raw"]),
                    cast(Decimal, row["close_raw"]),
                    int(row["volume_raw"]),
                    cast(Decimal, row["adj_close"]),
                )
            )
            provider_adj[(security_id, cast(date, row["session_date"]))] = cast(
                Decimal, row["adj_close"]
            )
        actions.extend(
            CanonicalAction(
                str(row["security_id"]),
                cast(date, row["effective_date"]),
                cast(Decimal, row["cash_dividend"]),
                cast(Decimal, row["split_ratio"]),
            )
            for row in old_actions
        )
        rebuilt = rebuild_back_adjusted_bars(tuple(raw_bars), tuple(actions))
        dataset_id = uuid.uuid5(uuid.NAMESPACE_URL, f"bird:v0.23:dataset:{DATASET_KEY}")
        coverage_start = min(item.session_date for item in rebuilt)
        document = {
            "contract_version": "v0.23.etf_canonical_dataset.v1",
            "dataset_key": DATASET_KEY,
            "member_count": len(assets),
            "row_count": len(rebuilt),
            "coverage_start": coverage_start.isoformat(),
            "coverage_end": EVALUATION_END.isoformat(),
            "price_semantics": (
                "split_normalized_ohlcv_dividends_capital_gains_"
                "backward_total_return_v3"
            ),
            "legacy_v6_rebuilt_not_overwritten": True,
            "created_by": created_by,
        }
        snapshot_rows = {symbol: snapshots[symbol] for symbol in identities}

        def write(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    """
                    INSERT INTO data.dataset_publication (
                      dataset_publication_id,artifact_id,cleaning_version_id,
                      calendar_version_id,dataset_key,version_number,dataset_kind,
                      value_kind,coverage_start,coverage_end,row_count
                    ) VALUES (
                      :id,:artifact,:cleaning,:calendar,:key,2,'canonical','daily_bar',
                      :start,:end,:rows
                    )
                    """
                ),
                {
                    "id": dataset_id,
                    "artifact": artifact_id,
                    "cleaning": cleaning_id,
                    "calendar": old["calendar_version_id"],
                    "key": DATASET_KEY,
                    "start": coverage_start,
                    "end": EVALUATION_END,
                    "rows": len(rebuilt),
                },
            )
            connection.execute(
                text(
                    "INSERT INTO data.dataset_input "
                    "(dataset_input_id,dataset_publication_id,upstream_dataset_publication_id,"
                    "role,ordinal) VALUES (:input,:dataset,:upstream,'legacy_v6_seed',0)"
                ),
                {
                    "input": uuid.uuid5(dataset_id, "input:legacy-v6"),
                    "dataset": dataset_id,
                    "upstream": old["dataset_publication_id"],
                },
            )
            for ordinal, (symbol, snapshot) in enumerate(snapshot_rows.items(), start=1):
                connection.execute(
                    text(
                        "INSERT INTO data.dataset_input "
                        "(dataset_input_id,dataset_publication_id,source_snapshot_id,"
                        "role,ordinal) VALUES "
                        "(:input,:dataset,:snapshot,'raw_etf_snapshot',:ordinal)"
                    ),
                    {
                        "input": uuid.uuid5(dataset_id, f"input:{symbol}"),
                        "dataset": dataset_id,
                        "snapshot": snapshot["source_snapshot_id"],
                        "ordinal": ordinal,
                    },
                )
            insert_bar = text(
                """
                INSERT INTO data.daily_bar (
                  dataset_publication_id,asset_id,session_date,open_raw,high_raw,
                  low_raw,close_raw,adj_close,open_adj,high_adj,low_adj,close_adj,
                  adjustment_factor,volume_raw
                ) VALUES (
                  :dataset,:asset,:session,:open,:high,:low,:close,:provider_adj,
                  :open_adj,:high_adj,:low_adj,:close_adj,:factor,:volume
                )
                """
            )
            for offset in range(0, len(rebuilt), 10_000):
                connection.execute(
                    insert_bar,
                    [
                        {
                            "dataset": dataset_id,
                            "asset": assets[uuid.UUID(item.symbol)],
                            "session": item.session_date,
                            "open": item.open_raw,
                            "high": item.high_raw,
                            "low": item.low_raw,
                            "close": item.close_raw,
                            "provider_adj": provider_adj[
                                (uuid.UUID(item.symbol), item.session_date)
                            ],
                            "open_adj": item.open_adj,
                            "high_adj": item.high_adj,
                            "low_adj": item.low_adj,
                            "close_adj": item.close_adj,
                            "factor": item.adjustment_factor,
                            "volume": item.volume_raw,
                        }
                        for item in rebuilt[offset : offset + 10_000]
                    ],
                )
            legacy_actions = tuple(
                item for item in actions if item.cash_dividend > 0 or item.split_ratio > 0
            )
            if legacy_actions:
                connection.execute(
                    text(
                        "INSERT INTO data.corporate_action "
                        "(dataset_publication_id,asset_id,effective_date,"
                        "cash_dividend,split_ratio) VALUES "
                        "(:dataset,:asset,:date,:dividend,:split)"
                    ),
                    [
                        {
                            "dataset": dataset_id,
                            "asset": assets[uuid.UUID(item.symbol)],
                            "date": item.effective_date,
                            "dividend": item.cash_dividend,
                            "split": item.split_ratio,
                        }
                        for item in legacy_actions
                    ],
                )
            capital_gains = tuple(
                item for item in actions if item.capital_gain_distribution > 0
            )
            if capital_gains:
                connection.execute(
                    text(
                        "INSERT INTO data.v023_capital_gain_distribution "
                        "(dataset_publication_id,asset_id,effective_date,"
                        "capital_gain_distribution,action_contract_version) VALUES "
                        "(:dataset,:asset,:date,:value,"
                        "'v0.23.etf_daily_market_actions.v1')"
                    ),
                    [
                        {
                            "dataset": dataset_id,
                            "asset": assets[uuid.UUID(item.symbol)],
                            "date": item.effective_date,
                            "value": item.capital_gain_distribution,
                        }
                        for item in capital_gains
                    ],
                )
            by_security: dict[uuid.UUID, list[CanonicalBar]] = {}
            for item in rebuilt:
                by_security.setdefault(uuid.UUID(item.symbol), []).append(item)
            for security_id, bars in by_security.items():
                dates = {item.session_date for item in bars}
                first, last = min(dates), max(dates)
                missing = sum(first <= item <= last and item not in dates for item in sessions)
                connection.execute(
                    text(
                        "INSERT INTO data.dataset_coverage "
                        "(dataset_coverage_id,dataset_publication_id,asset_id,subject_key,"
                        "coverage_start,coverage_end,observation_count,missing_count) "
                        "VALUES (:id,:dataset,:asset,:subject,:start,:end,:count,:missing)"
                    ),
                    {
                        "id": uuid.uuid5(dataset_id, f"coverage:{security_id}"),
                        "dataset": dataset_id,
                        "asset": assets[security_id],
                        "subject": str(security_id),
                        "start": first,
                        "end": last,
                        "count": len(bars),
                        "missing": missing,
                    },
                )

        dependencies = [
            DependencyInput(old["artifact_id"], "legacy_v6_dataset", 0),
            DependencyInput(raw_batch_id, "raw_candidate_batch", 0),
            DependencyInput(old_import_artifact_id, "external_import_manifest", 0),
            DependencyInput(issuer_evidence_id, "issuer_evidence_manifest", 0),
            DependencyInput(calendar_artifact_id, "calendar_version", 0),
            DependencyInput(cleaning_artifact_id, "cleaning_version", 0),
        ]
        dependencies.extend(
            DependencyInput(snapshot["artifact_id"], "raw_snapshot", ordinal)
            for ordinal, snapshot in enumerate(snapshot_rows.values())
        )
        ArtifactService(self._engine).publish(
            artifact_type="dataset_publication",
            artifact_key=DATASET_KEY,
            version_number=2,
            semantic_payload=document,
            content_payload=document,
            dependencies=tuple(dependencies),
            reason="publish v0.23 evidence-backed 24-ETF canonical Dataset",
            draft_writer=write,
        )
        return dataset_id

    def _dataset_calendar(self, dataset_id: uuid.UUID) -> uuid.UUID:
        with self._engine.connect() as connection:
            return cast(
                uuid.UUID,
                connection.scalar(
                    text(
                        "SELECT calendar_version_id FROM data.dataset_publication "
                        "WHERE dataset_publication_id=:dataset"
                    ),
                    {"dataset": dataset_id},
                ),
            )

    def _dataset_artifact(self, dataset_id: uuid.UUID) -> uuid.UUID:
        with self._engine.connect() as connection:
            return cast(
                uuid.UUID,
                connection.scalar(
                    text(
                        "SELECT artifact_id FROM data.dataset_publication "
                        "WHERE dataset_publication_id=:dataset"
                    ),
                    {"dataset": dataset_id},
                ),
            )

    def _all_identities(
        self, identities: dict[str, tuple[uuid.UUID, uuid.UUID, uuid.UUID]]
    ) -> dict[str, uuid.UUID]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT identifier.identifier_value,security.security_id
                      FROM catalog.security_identifier identifier
                      JOIN catalog.security security
                        ON security.security_id=identifier.security_id
                     WHERE identifier.provider_scope='catalog'
                       AND identifier.identifier_type='symbol'
                       AND identifier.identifier_value=ANY(:symbols)
                    """
                ),
                {"symbols": list(OLD_SYMBOLS)},
            ).all()
        result = {str(symbol): cast(uuid.UUID, security_id) for symbol, security_id in rows}
        result.update({symbol: value[1] for symbol, value in identities.items()})
        if len(result) != 24:
            raise ValueError("ETF v7 exact 24 Security identities are incomplete")
        return result

    def _ledger(self, universe_history_id: uuid.UUID) -> uuid.UUID:
        with self._engine.connect() as connection:
            return cast(
                uuid.UUID,
                connection.scalar(
                    text(
                        "SELECT universe_membership_ledger_id FROM "
                        "catalog.v022_universe_history_ledger_binding "
                        "WHERE universe_history_id=:history"
                    ),
                    {"history": universe_history_id},
                ),
            )

    def _formal_identities(
        self,
        identities: dict[str, uuid.UUID],
        dataset_id: uuid.UUID,
        quality_id: uuid.UUID,
        calendar_id: uuid.UUID,
    ) -> tuple[dict[str, uuid.UUID], tuple[str, ...]]:
        with self._engine.connect() as connection:
            report = cast(
                dict[str, Any],
                connection.scalar(
                    text(
                        "SELECT report_document FROM "
                        "data.v022_security_market_quality_report "
                        "WHERE security_market_quality_report_id=:quality"
                    ),
                    {"quality": quality_id},
                ),
            )
            session_dates = tuple(
                cast(date, item)
                for item in connection.scalars(
                    text(
                        "SELECT session_date FROM catalog.calendar_session "
                        "WHERE calendar_version_id=:calendar "
                        "AND session_date BETWEEN :start AND :end ORDER BY session_date"
                    ),
                    {
                        "calendar": calendar_id,
                        "start": WARMUP_START,
                        "end": EVALUATION_END,
                    },
                )
            )
            valid_rows = connection.execute(
                text(
                    "SELECT security.security_id,bar.session_date "
                    "FROM data.daily_bar bar JOIN catalog.security security "
                    "ON security.legacy_asset_id=bar.asset_id "
                    "WHERE bar.dataset_publication_id=:dataset AND bar.volume_raw>0"
                ),
                {"dataset": dataset_id},
            ).all()
        excluded = {
            uuid.UUID(str(item["subject_key"]))
            for item in report["issues"]
            if item["rule_code"] == "security_uniformly_excluded_provider_unavailable"
        }
        valid_by_security: dict[uuid.UUID, set[date]] = {}
        for security_id, session_date in valid_rows:
            valid_by_security.setdefault(cast(uuid.UUID, security_id), set()).add(
                cast(date, session_date)
            )
        eligible: set[uuid.UUID] = set()
        for security_id in identities.values():
            streak = 0
            for session_date in session_dates:
                streak = (
                    streak + 1
                    if session_date in valid_by_security.get(security_id, set())
                    else 0
                )
                if streak >= 504:
                    eligible.add(security_id)
                    break
        formal = {
            symbol: security_id
            for symbol, security_id in identities.items()
            if security_id in eligible and security_id not in excluded
        }
        isolated = tuple(sorted(set(identities).difference(formal)))
        return formal, isolated

    def _publish_cohorts(
        self,
        history_id: uuid.UUID,
        dataset_id: uuid.UUID,
        quality_id: uuid.UUID,
        calendar_id: uuid.UUID,
        created_by: str,
    ) -> dict[str, uuid.UUID]:
        result: dict[str, uuid.UUID] = {}
        service = EvaluationCohortPublicationService(self._engine)
        for frequency in ("weekly", "monthly"):
            publication = service.publish(
                EvaluationCohortSpec(
                    cohort_key=f"etf_common_v023_20_2007_2026_{frequency}_v3",
                    version_number=3,
                    research_tier="rankable_research",
                    frequency=cast(Any, frequency),
                    universe_history_id=history_id,
                    dataset_publication_id=dataset_id,
                    benchmark_dataset_publication_id=dataset_id,
                    security_market_quality_report_id=quality_id,
                    calendar_version_id=calendar_id,
                    warmup_start=WARMUP_START,
                    evaluation_start=EVALUATION_START,
                    evaluation_end=EVALUATION_END,
                    cost_bps_per_side=Decimal("5"),
                    created_by=created_by,
                )
            )
            result[frequency] = publication.evaluation_cohort_version_id
        return result

    def _publish_registry(
        self,
        identities: dict[str, tuple[uuid.UUID, uuid.UUID, uuid.UUID]],
        formal_security_ids: frozenset[uuid.UUID],
        identity_artifact_id: uuid.UUID,
        dataset_artifact_id: uuid.UUID,
        gate_artifact_id: uuid.UUID,
        weekly_runtime_artifact_id: uuid.UUID,
        monthly_runtime_artifact_id: uuid.UUID,
        created_by: str,
    ) -> uuid.UUID:
        with self._engine.connect() as connection:
            base = connection.execute(
                text(
                    "SELECT * FROM catalog.asset_registry_release "
                    "WHERE release_key=:key AND catalog_version='0.22.4'"
                ),
                {"key": REGISTRY_KEY},
            ).mappings().one()
            categories = connection.execute(
                text(
                    "SELECT * FROM catalog.asset_category "
                    "WHERE asset_registry_release_id=:release ORDER BY ordinal"
                ),
                {"release": base["asset_registry_release_id"]},
            ).mappings().all()
            profiles = connection.execute(
                text(
                    "SELECT * FROM catalog.security_profile "
                    "WHERE asset_registry_release_id=:release ORDER BY ordinal"
                ),
                {"release": base["asset_registry_release_id"]},
            ).mappings().all()
        release_id = uuid.uuid5(
            uuid.NAMESPACE_URL, f"bird:v0.23:asset-registry:{REGISTRY_VERSION}"
        )
        document = {
            "contract_version": "v0.23.etf_expanded_asset_registry.v1",
            "base_release_id": str(base["asset_registry_release_id"]),
            "added_symbols": list(identities),
            "formal_security_ids": sorted(str(item) for item in formal_security_ids),
            "created_by": created_by,
        }

        def write(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    "INSERT INTO catalog.asset_registry_release "
                    "(asset_registry_release_id,artifact_id,release_key,version_number,"
                    "catalog_version,as_of_date) VALUES "
                    "(:id,:artifact,:key,:version,:catalog,:as_of)"
                ),
                {
                    "id": release_id,
                    "artifact": artifact_id,
                    "key": REGISTRY_KEY,
                    "version": semantic_version_number(REGISTRY_VERSION),
                    "catalog": REGISTRY_VERSION,
                    "as_of": EVALUATION_END,
                },
            )
            category_ids: dict[str, uuid.UUID] = {}
            for category in categories:
                category_id = uuid.uuid5(release_id, f"category:{category['category_key']}")
                category_ids[str(category["category_key"])] = category_id
                connection.execute(
                    text(
                        "INSERT INTO catalog.asset_category "
                        "(asset_category_id,asset_registry_release_id,category_key,name,"
                        "description,ordinal) VALUES "
                        "(:id,:release,:key,:name,:description,:ordinal)"
                    ),
                    {
                        "id": category_id,
                        "release": release_id,
                        "key": category["category_key"],
                        "name": category["name"],
                        "description": category["description"],
                        "ordinal": category["ordinal"],
                    },
                )
            for profile in profiles:
                values = dict(profile)
                values["security_profile_id"] = uuid.uuid5(
                    release_id, f"profile:{profile['security_id']}"
                )
                values["asset_registry_release_id"] = release_id
                values["asset_category_id"] = category_ids[
                    next(
                        str(item["category_key"])
                        for item in categories
                        if item["asset_category_id"] == profile["asset_category_id"]
                    )
                ]
                values["aliases"] = json.dumps(values["aliases"])
                values["tags"] = json.dumps(values["tags"])
                values["missing_requirements"] = json.dumps(
                    values["missing_requirements"]
                )
                connection.execute(
                    text(
                        """
                        INSERT INTO catalog.security_profile (
                          security_profile_id,asset_registry_release_id,security_id,
                          asset_category_id,symbol,aliases,asset_class,instrument_type,
                          tradability,venue_mic,calendar_key,tags,maturity,target_maturity,
                          missing_requirements,search_document,ordinal
                        ) VALUES (
                          :security_profile_id,:asset_registry_release_id,:security_id,
                          :asset_category_id,:symbol,CAST(:aliases AS jsonb),
                          :asset_class,:instrument_type,:tradability,:venue_mic,
                          :calendar_key,CAST(:tags AS jsonb),:maturity,:target_maturity,
                          CAST(:missing_requirements AS jsonb),:search_document,:ordinal
                        )
                        """
                    ),
                    values,
                )
            fund_category = category_ids["funds"]
            start = len(profiles)
            for ordinal, (symbol, (_, security_id, _)) in enumerate(
                identities.items(), start=start
            ):
                formal = security_id in formal_security_ids
                connection.execute(
                    text(
                        """
                        INSERT INTO catalog.security_profile (
                          security_profile_id,asset_registry_release_id,security_id,
                          asset_category_id,symbol,aliases,asset_class,instrument_type,
                          tradability,venue_mic,calendar_key,tags,maturity,target_maturity,
                          missing_requirements,search_document,ordinal
                        ) VALUES (
                          :id,:release,:security,:category,:symbol,'[]'::jsonb,
                          'fund','ETF','tradable','XNYS','XNYS',
                          CAST(:tags AS jsonb),:maturity,:target_maturity,
                          CAST(:missing AS jsonb),:search,:ordinal
                        )
                        """
                    ),
                    {
                        "id": uuid.uuid5(release_id, f"profile:{security_id}"),
                        "release": release_id,
                        "security": security_id,
                        "category": fund_category,
                        "symbol": symbol,
                        "tags": json.dumps(
                            [
                                "v023",
                                "research_only",
                                "issuer_confirmed",
                                (
                                    "formal_cohort_eligible"
                                    if formal
                                    else "quality_isolated"
                                ),
                            ]
                        ),
                        "maturity": "strategy_ready" if formal else "cataloged",
                        "target_maturity": "strategy_ready",
                        "missing": json.dumps(
                            []
                            if formal
                            else ["continuous_504_session_eligibility"]
                        ),
                        "search": symbol.lower(),
                        "ordinal": ordinal,
                    },
                )

        ArtifactService(self._engine).publish(
            artifact_type="asset_registry_release",
            artifact_key=REGISTRY_KEY,
            version_number=semantic_version_number(REGISTRY_VERSION),
            semantic_payload=document,
            content_payload=document,
            dependencies=(
                DependencyInput(base["artifact_id"], "base_asset_registry", 0),
                DependencyInput(identity_artifact_id, "security_identity", 1),
                DependencyInput(dataset_artifact_id, "canonical_market_dataset", 2),
                DependencyInput(gate_artifact_id, "dataset_gate_assessment", 3),
                DependencyInput(weekly_runtime_artifact_id, "weekly_runtime", 4),
                DependencyInput(monthly_runtime_artifact_id, "monthly_runtime", 5),
            ),
            reason="append v0.23 expanded ETF Asset Registry",
            draft_writer=write,
        )
        return release_id
