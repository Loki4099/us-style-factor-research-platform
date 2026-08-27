from __future__ import annotations

import gzip
import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Engine, bindparam, text
from sqlalchemy.engine import Connection, RowMapping

from style_rotation.catalog.historical_universe import (
    HistoricalMembershipSnapshot,
    HistoricalSp500UniversePublication,
    HistoricalSp500UniversePublicationService,
    HistoricalSp500UniverseSpec,
    MembershipSecurityMapping,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.bundle import publish_data_bundle
from style_rotation.data.dataset_gate import (
    DatasetGateAssessmentService,
    DatasetGateAssessmentSpec,
    DatasetGateEvidenceRef,
    DatasetGateFinding,
)
from style_rotation.data.seed_import import (
    ExternalImportManifestPublication,
    ExternalImportManifestService,
    ExternalImportManifestSpec,
    ExternalImportObjectSpec,
)
from style_rotation.experiment.evaluation_cohort import (
    EvaluationCohortPublicationService,
    EvaluationCohortSpec,
)
from style_rotation.lineage.service import ArtifactService, DependencyInput
from style_rotation.v022.cohort_runtime_contract import CohortRuntimeContractService
from style_rotation.v022.market_data_closure import MarketDataClosureAuditor

RAW_FINGERPRINT = "5844f075613a3f99dba03f1db3fdfab9942261d6b661379ad9a97f1f682b2bc2"
CANONICAL_FINGERPRINT = "94b9395ebe4d683df2830d4c88341b7954196ca585e06ca7922515bd7aa74d90"
QUALITY_FINGERPRINT = "b9a7b0718025922de5adfca3f863ebd080b4caef7bb1de1b0b7bedbee7c1a71b"
MANIFEST_FINGERPRINT = "aea963197eb7c1c866e54f5739a3a2b81edb2d87c13a53e7b35db5600f4a5c5b"
CALENDAR_VERSION_ID = uuid.UUID("71662bd1-3204-46ee-a5d5-f603ad0c09b0")

DATASET_KEY = "us_etf_daily_market_exact20"
QUALITY_KEY = "us_etf_exact20_quality"
GATE_KEY = "us_etf_exact20_gate"
UNIVERSE_KEY = "us_etf_exact20_universe"
METHODOLOGY_KEY = "us_etf_exact20_universe"
WEEKLY_COHORT_KEY = "us_etf_exact20_weekly"
MONTHLY_COHORT_KEY = "us_etf_exact20_monthly"
REGISTRY_KEY = "v022_sp500_asset_registry"
REGISTRY_VERSION_NUMBER = 23006
REGISTRY_CATALOG_VERSION = "0.23.4"
ASSET_SET_KEY = "us_etf_exact20_v1"

WARMUP_START = date(2004, 12, 31)
EVALUATION_START = date(2007, 1, 3)
EVALUATION_END = date(2026, 6, 30)
EXPECTED_SESSIONS = 5407
EXPECTED_ROWS = 108_140
PUBLICATION_VERSION = 3
DATA_BUNDLE_VERSION = 8


@dataclass(frozen=True, slots=True)
class Exact20Publication:
    import_manifest_artifact_id: uuid.UUID
    identity_artifact_id: uuid.UUID
    cleaning_version_id: uuid.UUID
    calendar_version_id: uuid.UUID
    dataset_publication_id: uuid.UUID
    dataset_fingerprint: str
    quality_report_id: uuid.UUID
    quality_artifact_id: uuid.UUID
    quality_fingerprint: str
    gate_id: uuid.UUID
    gate_fingerprint: str
    universe_history_id: uuid.UUID
    universe_fingerprint: str
    weekly_cohort_id: uuid.UUID
    monthly_cohort_id: uuid.UUID
    weekly_runtime_id: uuid.UUID
    monthly_runtime_id: uuid.UUID
    weekly_closure_passed: bool
    monthly_closure_passed: bool
    registry_release_id: uuid.UUID
    registry_fingerprint: str
    data_bundle_version_id: uuid.UUID
    data_bundle_fingerprint: str
    member_count: int
    row_count: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class Exact20EtfEnvironmentService:
    """Publish the frozen exact-20 ETF closure into a non-formal database."""

    def __init__(self, engine: Engine, *, project_root: Path) -> None:
        self._engine = engine
        self._root = project_root.resolve()
        self._manifest_path = self._root / "v0.23/manifests/us_etf_exact20_v1.json"
        self._raw_path = self._root / "v0.23/artifacts/etf_exact20_raw_wp1/batch.v1.json"
        self._canonical_root = self._root / "v0.23/artifacts/etf_exact20_canonical_wp2"
        self._canonical_path = self._canonical_root / "canonical-manifest.v1.json"
        self._quality_path = self._root / "v0.23/artifacts/etf_exact20_quality_wp3/quality.v1.json"

    def publish(self, *, created_by: str) -> Exact20Publication:
        if not created_by.strip():
            raise ValueError("exact20 publisher is required")
        manifest, raw, canonical, quality = self._portable_inputs()
        members = tuple(manifest["members"])
        identities = self._identities(members)
        calendar_artifact = self._calendar_artifact()
        base_registry = self._base_registry()
        imported = self._publish_import_manifest(created_by)
        identity_artifact = self._publish_identity(
            members, identities, imported.artifact_id, base_registry, created_by
        )
        cleaning_id, cleaning_artifact = self._publish_cleaning(
            imported.artifact_id, identity_artifact, created_by
        )
        dataset_id, dataset_artifact, dataset_fingerprint = self._publish_dataset(
            members,
            identities,
            canonical,
            imported.artifact_id,
            identity_artifact,
            cleaning_id,
            cleaning_artifact,
            calendar_artifact,
            created_by,
        )
        quality_id, quality_artifact, quality_db_fingerprint = self._publish_quality(
            dataset_id,
            dataset_artifact,
            imported,
            calendar_artifact,
            quality,
            created_by,
        )
        universe = self._publish_universe(members, identities, imported.artifact_id, created_by)
        ledger_id = self._ledger(universe.universe_history_id)
        gate = DatasetGateAssessmentService(self._engine).publish(
            DatasetGateAssessmentSpec(
                dataset_publication_id=dataset_id,
                universe_membership_ledger_id=ledger_id,
                gate_key=GATE_KEY,
                version_number=PUBLICATION_VERSION,
                assessed_coverage_start=WARMUP_START,
                assessed_coverage_end=EVALUATION_END,
                ranking_eligibility="rankable_research",
                product_eligibility="eligible_with_warnings",
                evidence=(
                    DatasetGateEvidenceRef(identity_artifact, "supporting_evidence"),
                    DatasetGateEvidenceRef(imported.artifact_id, "supporting_evidence"),
                ),
                findings=(
                    DatasetGateFinding(
                        "historical_membership_retrospective",
                        "membership",
                        "warning",
                        "none",
                        "warning",
                        evidence_artifact_id=identity_artifact,
                        details={"universe": "frozen exact20 ETF", "pit_claimed": False},
                    ),
                    DatasetGateFinding(
                        "retrospective_price_snapshot",
                        "data_provenance",
                        "warning",
                        "none",
                        "warning",
                        evidence_artifact_id=imported.artifact_id,
                        details={"provider": "Yahoo", "usage_scope": "local_research"},
                    ),
                    DatasetGateFinding(
                        "spy_candidate_benchmark_overlap_disclosed",
                        "benchmark_calendar",
                        "notice",
                        "none",
                        "none",
                        evidence_artifact_id=identity_artifact,
                    ),
                ),
                uniform_exclusions=(),
                created_by=created_by,
                deterministic_artifact_id=True,
            )
        )
        self._analyze_cohort_inputs()
        cohorts = self._publish_cohorts(
            universe.universe_history_id, dataset_id, quality_id, created_by
        )
        runtime_service = CohortRuntimeContractService(self._engine)
        weekly_runtime = runtime_service.publish(
            evaluation_cohort_version_id=cohorts["weekly"],
            dataset_gate_assessment_id=gate.dataset_gate_assessment_id,
            created_by=created_by,
            deterministic_artifact_id=True,
        )
        monthly_runtime = runtime_service.publish(
            evaluation_cohort_version_id=cohorts["monthly"],
            dataset_gate_assessment_id=gate.dataset_gate_assessment_id,
            created_by=created_by,
            deterministic_artifact_id=True,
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
            raise ValueError("exact20 weekly/monthly market-data closure failed")
        registry_id, registry_fp = self._publish_registry(
            base_registry,
            members,
            identity_artifact,
            dataset_artifact,
            gate.artifact_id,
            weekly_runtime.artifact_id,
            monthly_runtime.artifact_id,
            created_by,
        )
        self._validate_staging_closure(
            dataset_id,
            quality_id,
            gate.dataset_gate_assessment_id,
            universe.universe_history_id,
            cohorts,
            weekly_runtime.evaluation_cohort_runtime_contract_id,
            monthly_runtime.evaluation_cohort_runtime_contract_id,
            registry_id,
        )
        bundle_id, bundle_fp = self._publish_data_bundle(dataset_artifact)
        return Exact20Publication(
            imported.artifact_id,
            identity_artifact,
            cleaning_id,
            CALENDAR_VERSION_ID,
            dataset_id,
            dataset_fingerprint,
            quality_id,
            quality_artifact,
            quality_db_fingerprint,
            gate.dataset_gate_assessment_id,
            gate.assessment_fingerprint,
            universe.universe_history_id,
            self._artifact_fingerprint(universe.universe_history_artifact_id),
            cohorts["weekly"],
            cohorts["monthly"],
            weekly_runtime.evaluation_cohort_runtime_contract_id,
            monthly_runtime.evaluation_cohort_runtime_contract_id,
            True,
            True,
            registry_id,
            registry_fp,
            bundle_id,
            bundle_fp,
            len(members),
            EXPECTED_ROWS,
        )

    def _publish_data_bundle(self, dataset_artifact_id: uuid.UUID) -> tuple[uuid.UUID, str]:
        with self._engine.connect() as connection:
            inputs = (
                connection.execute(
                    text(
                        "SELECT "
                        "(SELECT artifact_id FROM data.dataset_publication "
                        " WHERE dataset_key='dgs3mo_canonical' AND version_number=3) rate_artifact,"
                        "(SELECT artifact_id FROM data.dataset_publication "
                        " WHERE dataset_key='dgs3mo_reserve_return' "
                        "AND version_number=5) reserve_artifact,"
                        "(SELECT artifact_id FROM catalog.calendar_version "
                        " WHERE calendar_version_id=:calendar) calendar_artifact"
                    ),
                    {"calendar": CALENDAR_VERSION_ID},
                )
                .mappings()
                .one()
            )
        if any(
            inputs[key] is None
            for key in ("rate_artifact", "reserve_artifact", "calendar_artifact")
        ):
            raise ValueError("exact20 Data Bundle rate/reserve/calendar inputs are incomplete")
        _definition, version = publish_data_bundle(
            self._engine,
            dataset_artifact_id,
            cast(uuid.UUID, inputs["rate_artifact"]),
            cast(uuid.UUID, inputs["reserve_artifact"]),
            cast(uuid.UUID, inputs["calendar_artifact"]),
            version_number=DATA_BUNDLE_VERSION,
            market_dataset_key=DATASET_KEY,
            deterministic_ids=True,
        )
        with self._engine.connect() as connection:
            bundle_id = connection.scalar(
                text(
                    "SELECT data_bundle_version_id FROM data.data_bundle_version "
                    "WHERE artifact_id=:artifact"
                ),
                {"artifact": version.artifact_id},
            )
        if bundle_id is None:
            raise ValueError("exact20 Data Bundle relational identity is missing")
        return cast(uuid.UUID, bundle_id), version.semantic_fingerprint

    def _analyze_cohort_inputs(self) -> None:
        """Refresh planner stats after the 108,140-row append and before Cohort."""

        with self._engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.exec_driver_sql("ANALYZE data.daily_bar")
            connection.exec_driver_sql("ANALYZE catalog.security")
            connection.exec_driver_sql("ANALYZE catalog.calendar_session")

    def _portable_inputs(
        self,
    ) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
        manifest = _json_object(self._manifest_path)
        raw = _json_object(self._raw_path)
        canonical = _json_object(self._canonical_path)
        quality = _json_object(self._quality_path)
        expected = {
            "manifest": (manifest.get("fingerprint"), MANIFEST_FINGERPRINT),
            "raw": (raw.get("batch_fingerprint"), RAW_FINGERPRINT),
            "canonical": (canonical.get("dataset_fingerprint"), CANONICAL_FINGERPRINT),
            "quality": (quality.get("quality_fingerprint"), QUALITY_FINGERPRINT),
        }
        # The manifest fingerprint is deliberately external to its own JSON document.
        expected["manifest"] = (canonical.get("exact20_manifest_fingerprint"), MANIFEST_FINGERPRINT)
        for label, (actual, frozen) in expected.items():
            if actual != frozen:
                raise ValueError(f"locked {label} fingerprint mismatch")
        symbols = tuple(item["symbol"] for item in manifest["members"])
        if len(symbols) != 20 or len(set(symbols)) != 20:
            raise ValueError("exact20 Manifest must contain exactly 20 unique members")
        if canonical.get("member_count") != 20 or quality.get("error_count") != 0:
            raise ValueError("portable Canonical/Quality gate is not clean exact20")
        if quality.get("unresolved_review_count") != 0:
            raise ValueError("portable Quality contains unresolved reviews")
        return manifest, raw, canonical, quality

    def _identities(
        self, members: tuple[dict[str, Any], ...]
    ) -> dict[str, tuple[uuid.UUID, uuid.UUID]]:
        ids = [uuid.UUID(item["security_id"]) for item in members]
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT security_id,legacy_asset_id FROM catalog.security "
                    "WHERE security_id IN :ids"
                ).bindparams(bindparam("ids", expanding=True)),
                {"ids": ids},
            ).all()
        by_id = {cast(uuid.UUID, sid): cast(uuid.UUID, aid) for sid, aid in rows}
        result: dict[str, tuple[uuid.UUID, uuid.UUID]] = {}
        for item in members:
            security_id = uuid.UUID(item["security_id"])
            if security_id not in by_id or by_id[security_id] is None:
                raise ValueError(f"missing permanent/legacy identity for {item['symbol']}")
            result[item["symbol"]] = (security_id, by_id[security_id])
        return result

    def _calendar_artifact(self) -> uuid.UUID:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT version.artifact_id,artifact.status,count(session.session_date) "
                        "FILTER (WHERE session.session_date BETWEEN :start AND :end) AS sessions "
                        "FROM catalog.calendar_version version "
                        "JOIN lineage.artifact artifact ON "
                        "artifact.artifact_id=version.artifact_id "
                        "JOIN catalog.calendar_session session ON session.calendar_version_id="
                        "version.calendar_version_id WHERE version.calendar_version_id=:calendar "
                        "GROUP BY version.artifact_id,artifact.status"
                    ),
                    {"calendar": CALENDAR_VERSION_ID, "start": WARMUP_START, "end": EVALUATION_END},
                )
                .mappings()
                .one()
            )
        if row["status"] != "published" or int(row["sessions"]) != EXPECTED_SESSIONS:
            raise ValueError("frozen XNYS calendar is incomplete")
        return cast(uuid.UUID, row["artifact_id"])

    def _base_registry(self) -> RowMapping:
        with self._engine.connect() as connection:
            rows = (
                connection.execute(
                    text(
                        "SELECT release.*,artifact.status "
                        "FROM catalog.asset_registry_release release "
                        "JOIN lineage.artifact artifact ON "
                        "artifact.artifact_id=release.artifact_id "
                        "WHERE release.release_key=:key AND release.catalog_version='0.22.3' "
                        "AND artifact.status='published' "
                        "ORDER BY release.version_number DESC"
                    ),
                    {"key": REGISTRY_KEY},
                )
                .mappings()
                .all()
            )
        if not rows:
            raise ValueError("frozen complete Registry 0.22.3 baseline was not resolved")
        return rows[0]

    def _publish_import_manifest(self, created_by: str) -> ExternalImportManifestPublication:
        raw = json.loads(self._raw_path.read_text(encoding="utf-8"))
        canonical = json.loads(self._canonical_path.read_text(encoding="utf-8"))
        quality_root = self._quality_path.parent
        inputs: list[tuple[str, str, Path, str | None]] = [
            (
                "universe_manifest",
                f"manifest/{self._manifest_path.name}",
                self._manifest_path,
                MANIFEST_FINGERPRINT,
            ),
            ("raw_batch", "raw/batch.v1.json", self._raw_path, RAW_FINGERPRINT),
            (
                "raw_verification",
                "raw/verification.v1.json",
                self._raw_path.parent / "verification.v1.json",
                None,
            ),
            (
                "raw_attempt_ledger",
                "raw/staging-ledger.json",
                self._raw_path.parent / "staging-ledger.json",
                None,
            ),
            (
                "canonical_manifest",
                "canonical/canonical-manifest.v1.json",
                self._canonical_path,
                CANONICAL_FINGERPRINT,
            ),
            (
                "canonical_actions",
                "canonical/actions.json",
                self._canonical_root / "actions.json",
                None,
            ),
            (
                "canonical_reconciliation",
                "canonical/old5-reconciliation.v1.json",
                self._canonical_root / "old5-reconciliation.v1.json",
                None,
            ),
            (
                "canonical_verification",
                "canonical/verification.v1.json",
                self._canonical_root / "verification.v1.json",
                None,
            ),
            ("quality_report", "quality/quality.v1.json", self._quality_path, QUALITY_FINGERPRINT),
            (
                "quality_calendar",
                "quality/xnys-calendar.v1.json",
                quality_root / "xnys-calendar.v1.json",
                None,
            ),
            (
                "quality_version_diff",
                "quality/version-diff.v1.json",
                quality_root / "version-diff.v1.json",
                None,
            ),
            (
                "quality_verification",
                "quality/verification.v1.json",
                quality_root / "verification.v1.json",
                None,
            ),
        ]
        inputs.extend(
            (
                "raw_payload",
                f"raw/{item['payload_path']}",
                self._raw_path.parent / item["payload_path"],
                item["payload_sha256"],
            )
            for item in raw["snapshots"]
        )
        inputs.extend(
            (
                "canonical_partition",
                f"canonical/{item['path']}",
                self._canonical_root / item["path"],
                item["compressed_sha256"],
            )
            for item in canonical["partitions"]
        )
        objects = []
        for role, logical_key, path, fingerprint in inputs:
            payload = path.read_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            if role in {"raw_payload", "canonical_partition"} and digest != fingerprint:
                raise ValueError(f"portable object hash mismatch: {logical_key}")
            objects.append(
                ExternalImportObjectSpec(
                    object_role=role,
                    logical_key=logical_key,
                    media_type=("application/gzip" if path.suffix == ".gz" else "application/json"),
                    content_sha256=digest,
                    size_bytes=len(payload),
                    source_uri=f"content:sha256/{digest}",
                    license_key="yahoo_personal_internal_research_v1",
                    provenance_status="verified",
                    usage_scope="local_research",
                    provider_key="yahoo"
                    if role in {"raw_batch", "raw_payload", "canonical_partition"}
                    else None,
                    metadata={"locked_fingerprint": fingerprint} if fingerprint else {},
                )
            )
        return ExternalImportManifestService(self._engine).publish(
            ExternalImportManifestSpec(
                manifest_key="us_etf_exact20_wp4_inputs",
                version_number=PUBLICATION_VERSION,
                source_project_key="migratory_bird",
                source_release_key=CANONICAL_FINGERPRINT,
                objects=tuple(objects),
                created_by=created_by,
                deterministic_artifact_id=True,
            )
        )

    def _publish_identity(
        self,
        members: tuple[dict[str, Any], ...],
        identities: dict[str, tuple[uuid.UUID, uuid.UUID]],
        import_artifact: uuid.UUID,
        base_registry: RowMapping,
        created_by: str,
    ) -> uuid.UUID:
        document = {
            "contract_version": "v0.23.etf_exact20_identity_binding.v1",
            "manifest_fingerprint": MANIFEST_FINGERPRINT,
            "base_registry_release_id": str(base_registry["asset_registry_release_id"]),
            "members": [
                {
                    "ordinal": item["ordinal"],
                    "symbol": item["symbol"],
                    "security_id": str(identities[item["symbol"]][0]),
                    "legacy_asset_id": str(identities[item["symbol"]][1]),
                    "listing_date": item["listing_date"],
                    "venue_mic": item["venue_mic"],
                    "currency": item["currency"],
                    "subtype": item["subtype"],
                }
                for item in members
            ],
        }
        return (
            ArtifactService(self._engine)
            .publish(
                artifact_type="v023_etf_exact20_identity",
                artifact_key="us_etf_exact20_identity",
                version_number=PUBLICATION_VERSION,
                semantic_payload=document,
                content_payload=document,
                dependencies=(
                    DependencyInput(
                        cast(uuid.UUID, base_registry["artifact_id"]), "base_registry", 0
                    ),
                    DependencyInput(import_artifact, "exact20_manifest", 1),
                ),
                reason="publish exact20 permanent identity binding",
                deterministic_artifact_id=True,
            )
            .artifact_id
        )

    def _publish_cleaning(
        self, import_artifact: uuid.UUID, identity_artifact: uuid.UUID, created_by: str
    ) -> tuple[uuid.UUID, uuid.UUID]:
        with self._engine.connect() as connection:
            base = (
                connection.execute(
                    text(
                        "SELECT definition.cleaning_definition_id,release.artifact_id "
                        "FROM data.cleaning_definition definition "
                        "JOIN data.data_contract_release release "
                        "ON release.data_contract_release_id=definition.data_contract_release_id "
                        "WHERE definition.cleaning_key='adjusted_ohlc' "
                        "ORDER BY release.version_number DESC LIMIT 1"
                    )
                )
                .mappings()
                .one()
            )
        cleaning_id = uuid.uuid5(uuid.NAMESPACE_URL, "bird:v0.23:cleaning:etf-exact20-v2")
        document = {
            "contract_version": "v0.23.etf_exact20_canonical.v1",
            "implementation_key": "style_rotation.v023.etf_exact20_canonical",
            "implementation_version": "1",
            "raw_as_traded": "future cumulative split reversal",
            "split_adjusted": "provider split-normalized OHLCV",
            "total_return": "split-adjusted close plus cash distributions",
            "fill_policy": "none",
            "repair": False,
        }

        def write(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    "INSERT INTO data.cleaning_version "
                    "(cleaning_version_id,cleaning_definition_id,artifact_id,version_number,"
                    "implementation_key,implementation_version,configuration) VALUES "
                    "(:id,:definition,:artifact,4,:key,'2',CAST(:document AS jsonb))"
                ),
                {
                    "id": cleaning_id,
                    "definition": base["cleaning_definition_id"],
                    "artifact": artifact_id,
                    "key": document["implementation_key"],
                    "document": _json(document),
                },
            )

        publication = ArtifactService(self._engine).publish(
            artifact_type="cleaning_version",
            artifact_key="adjusted_ohlc",
            version_number=4,
            semantic_payload=document,
            content_payload=document,
            dependencies=(
                DependencyInput(cast(uuid.UUID, base["artifact_id"]), "data_contract_release", 0),
                DependencyInput(import_artifact, "raw_canonical_contract", 1),
                DependencyInput(identity_artifact, "identity_evidence", 2),
            ),
            reason="publish exact20 transparent ETF cleaning",
            draft_writer=write,
            deterministic_artifact_id=True,
        )
        return cleaning_id, publication.artifact_id

    def _publish_dataset(
        self,
        members: tuple[dict[str, Any], ...],
        identities: dict[str, tuple[uuid.UUID, uuid.UUID]],
        canonical: dict[str, Any],
        import_artifact: uuid.UUID,
        identity_artifact: uuid.UUID,
        cleaning_id: uuid.UUID,
        cleaning_artifact: uuid.UUID,
        calendar_artifact: uuid.UUID,
        created_by: str,
    ) -> tuple[uuid.UUID, uuid.UUID, str]:
        sessions = self._sessions()
        bars: list[dict[str, Any]] = []
        coverage: list[dict[str, Any]] = []
        for partition in canonical["partitions"]:
            symbol = partition["symbol"]
            path = self._canonical_root / partition["path"]
            if hashlib.sha256(path.read_bytes()).hexdigest() != partition["compressed_sha256"]:
                raise ValueError(f"canonical partition hash mismatch: {symbol}")
            member_rows = []
            with gzip.open(path, "rt", encoding="utf-8") as handle:
                for line in handle:
                    row = json.loads(line)
                    session = date.fromisoformat(row["session_date"])
                    if session < WARMUP_START or session > EVALUATION_END:
                        continue
                    member_rows.append(row)
            dates = tuple(date.fromisoformat(item["session_date"]) for item in member_rows)
            if dates != sessions:
                raise ValueError(f"{symbol} does not contain exact 5407-session coverage")
            asset_id = identities[symbol][1]
            for row in member_rows:
                raw = row["raw_as_traded_ohlcv"]
                split = row["split_adjusted_ohlcv"]
                tri = Decimal(row["total_return_index"])
                split_close = Decimal(split["close"])
                scale = tri / split_close
                bars.append(
                    {
                        "dataset": None,
                        "asset": asset_id,
                        "session": date.fromisoformat(row["session_date"]),
                        "open_raw": Decimal(raw["open"]),
                        "high_raw": Decimal(raw["high"]),
                        "low_raw": Decimal(raw["low"]),
                        "close_raw": Decimal(raw["close"]),
                        "adj_close": Decimal(row["provider_adj_close"]),
                        "open_adj": Decimal(split["open"]) * scale,
                        "high_adj": Decimal(split["high"]) * scale,
                        "low_adj": Decimal(split["low"]) * scale,
                        "close_adj": tri,
                        "factor": tri / Decimal(raw["close"]),
                        # The relational v0.22 schema has one integer volume column.
                        # Preserve provider split-normalized volume there.  The
                        # sometimes fractional implied raw-as-traded volume remains
                        # losslessly available in the locked portable Canonical row.
                        "volume": relational_provider_volume(row),
                    }
                )
            coverage.append(
                {
                    "asset": asset_id,
                    "subject": str(identities[symbol][0]),
                    "symbol": symbol,
                }
            )
        if len(bars) != EXPECTED_ROWS or len(coverage) != 20:
            raise ValueError("exact20 formal Dataset must contain 20 x 5407 rows")
        actions_document = json.loads(
            (self._canonical_root / "actions.json").read_text(encoding="utf-8")
        )
        actions = tuple(
            item
            for item in actions_document["actions"]
            if WARMUP_START <= date.fromisoformat(item["effective_date"]) <= EVALUATION_END
        )
        dataset_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.23:dataset:{DATASET_KEY}:v3:{CANONICAL_FINGERPRINT}:2004-12-31:2026-06-30",
        )
        for item in bars:
            item["dataset"] = dataset_id
        document = {
            "contract_version": "v0.23.etf_exact20_dataset_publication.v1",
            "dataset_key": DATASET_KEY,
            "version_number": PUBLICATION_VERSION,
            "raw_batch_fingerprint": RAW_FINGERPRINT,
            "canonical_fingerprint": CANONICAL_FINGERPRINT,
            "quality_input_fingerprint": QUALITY_FINGERPRINT,
            "manifest_fingerprint": MANIFEST_FINGERPRINT,
            "member_count": 20,
            "row_count": EXPECTED_ROWS,
            "coverage_start": WARMUP_START.isoformat(),
            "coverage_end": EVALUATION_END.isoformat(),
            "calendar_session_count": EXPECTED_SESSIONS,
            "price_semantics": (
                "raw_as_traded_ohlc__provider_split_normalized_integer_volume__"
                "transparent_total_return_adjusted_ohlc__"
                "provider_adjclose_reconciliation_only_v2"
            ),
            "relational_volume_resolution": (
                "volume_raw stores provider_split_normalized integer volume; "
                "fractional implied raw-as-traded volume is portable-canonical-only"
            ),
        }

        def write(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    "INSERT INTO data.dataset_publication "
                    "(dataset_publication_id,artifact_id,cleaning_version_id,calendar_version_id,"
                    "dataset_key,version_number,dataset_kind,value_kind,"
                    "coverage_start,coverage_end,row_count) "
                    "VALUES (:id,:artifact,:cleaning,:calendar,:key,3,'canonical','daily_bar',"
                    ":start,:end,:rows)"
                ),
                {
                    "id": dataset_id,
                    "artifact": artifact_id,
                    "cleaning": cleaning_id,
                    "calendar": CALENDAR_VERSION_ID,
                    "key": DATASET_KEY,
                    "start": WARMUP_START,
                    "end": EVALUATION_END,
                    "rows": EXPECTED_ROWS,
                },
            )
            statement = text(
                "INSERT INTO data.daily_bar "
                "(dataset_publication_id,asset_id,session_date,open_raw,high_raw,low_raw,"
                "close_raw,adj_close,open_adj,high_adj,low_adj,"
                "close_adj,adjustment_factor,volume_raw) "
                "VALUES (:dataset,:asset,:session,:open_raw,:high_raw,:low_raw,:close_raw,"
                ":adj_close,:open_adj,:high_adj,:low_adj,:close_adj,:factor,:volume)"
            )
            for offset in range(0, len(bars), 5000):
                connection.execute(statement, bars[offset : offset + 5000])
            for item in coverage:
                connection.execute(
                    text(
                        "INSERT INTO data.dataset_coverage "
                        "(dataset_coverage_id,dataset_publication_id,asset_id,subject_key,"
                        "coverage_start,coverage_end,observation_count,missing_count) VALUES "
                        "(:id,:dataset,:asset,:subject,:start,:end,:count,0)"
                    ),
                    {
                        "id": uuid.uuid5(dataset_id, f"coverage:{item['subject']}"),
                        "dataset": dataset_id,
                        "asset": item["asset"],
                        "subject": item["subject"],
                        "start": WARMUP_START,
                        "end": EVALUATION_END,
                        "count": EXPECTED_SESSIONS,
                    },
                )
            standard = [
                item
                for item in actions
                if Decimal(item["cash_dividend"]) > 0 or Decimal(item["split_ratio"]) > 0
            ]
            if standard:
                connection.execute(
                    text(
                        "INSERT INTO data.corporate_action "
                        "(dataset_publication_id,asset_id,effective_date,"
                        "cash_dividend,split_ratio) "
                        "VALUES (:dataset,:asset,:date,:cash,:split)"
                    ),
                    [
                        {
                            "dataset": dataset_id,
                            "asset": identities[item["symbol"]][1],
                            "date": date.fromisoformat(item["effective_date"]),
                            "cash": Decimal(item["cash_dividend"]),
                            "split": Decimal(item["split_ratio"]),
                        }
                        for item in standard
                    ],
                )
            capital = [item for item in actions if Decimal(item["capital_gain_distribution"]) > 0]
            if capital:
                connection.execute(
                    text(
                        "INSERT INTO data.v023_capital_gain_distribution "
                        "(dataset_publication_id,asset_id,effective_date,capital_gain_distribution,"
                        "action_contract_version) VALUES (:dataset,:asset,:date,:value,"
                        "'v0.23.etf_exact20_action.v1')"
                    ),
                    [
                        {
                            "dataset": dataset_id,
                            "asset": identities[item["symbol"]][1],
                            "date": date.fromisoformat(item["effective_date"]),
                            "value": Decimal(item["capital_gain_distribution"]),
                        }
                        for item in capital
                    ],
                )

        publication = ArtifactService(self._engine).publish(
            artifact_type="dataset_publication",
            artifact_key=DATASET_KEY,
            version_number=PUBLICATION_VERSION,
            semantic_payload=document,
            content_payload={
                **document,
                "canonical_partition_fingerprints": [
                    item["uncompressed_sha256"] for item in canonical["partitions"]
                ],
            },
            dependencies=(
                DependencyInput(import_artifact, "external_import_manifest", 0),
                DependencyInput(calendar_artifact, "calendar_version", 1),
                DependencyInput(cleaning_artifact, "cleaning_version", 2),
                DependencyInput(identity_artifact, "security_identity", 3),
            ),
            reason="publish frozen exact20 ETF canonical Dataset",
            draft_writer=write,
            deterministic_artifact_id=True,
        )
        return dataset_id, publication.artifact_id, publication.semantic_fingerprint

    def _publish_quality(
        self,
        dataset_id: uuid.UUID,
        dataset_artifact: uuid.UUID,
        imported: Any,
        calendar_artifact: uuid.UUID,
        quality: dict[str, Any],
        created_by: str,
    ) -> tuple[uuid.UUID, uuid.UUID, str]:
        document = {
            "contract_version": "v0.23.etf_exact20_quality_binding.v1",
            "dataset_publication_id": str(dataset_id),
            "external_import_manifest_id": str(imported.external_import_manifest_id),
            "calendar_version_id": str(CALENDAR_VERSION_ID),
            "research_tier": "rankable_research",
            "price_semantics": (
                "raw_as_traded_ohlc__provider_split_normalized_integer_volume__"
                "transparent_total_return_adjusted_ohlc__"
                "provider_adjclose_reconciliation_only_v2"
            ),
            "locked_quality_fingerprint": QUALITY_FINGERPRINT,
            "locked_version_diff_fingerprint": quality["version_diff_fingerprint"],
            "portable_quality_object": {
                "logical_path": "v0.23/artifacts/etf_exact20_quality_wp3/quality.v1.json",
                "content_sha256": hashlib.sha256(self._quality_path.read_bytes()).hexdigest(),
                "quality_fingerprint": QUALITY_FINGERPRINT,
            },
            "error_count": 0,
            "resolved_review_count": quality["review_count"],
            "unresolved_review_count": 0,
            "member_count": 20,
            "bar_count": EXPECTED_ROWS,
            "coverage_start": WARMUP_START.isoformat(),
            "coverage_end": EVALUATION_END.isoformat(),
            "issues": quality["findings"],
        }
        fingerprint = sha256_hexdigest(document)
        report_id = uuid.uuid5(uuid.NAMESPACE_URL, f"bird:v0.23:quality:{fingerprint}")

        def write(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    "INSERT INTO data.v022_security_market_quality_report "
                    "(security_market_quality_report_id,artifact_id,yahoo_ingestion_plan_id,"
                    "yahoo_ingestion_plan_artifact_id,source_dataset_publication_id,"
                    "source_dataset_artifact_id,external_import_manifest_id,"
                    "external_import_manifest_artifact_id,calendar_version_id,calendar_artifact_id,"
                    "report_key,version_number,research_tier,error_count,warning_count,"
                    "unavailable_segment_count,report_document,"
                    "report_fingerprint,created_by) VALUES "
                    "(:id,:artifact,NULL,NULL,:dataset,:dataset_artifact,:manifest,:manifest_artifact,"
                    ":calendar,:calendar_artifact,:key,3,'rankable_research',0,:warnings,0,"
                    "CAST(:document AS jsonb),:fingerprint,:created_by)"
                ),
                {
                    "id": report_id,
                    "artifact": artifact_id,
                    "dataset": dataset_id,
                    "dataset_artifact": dataset_artifact,
                    "manifest": imported.external_import_manifest_id,
                    "manifest_artifact": imported.artifact_id,
                    "calendar": CALENDAR_VERSION_ID,
                    "calendar_artifact": calendar_artifact,
                    "key": QUALITY_KEY,
                    "warnings": int(quality["review_count"]),
                    "document": _json(document),
                    "fingerprint": fingerprint,
                    "created_by": created_by,
                },
            )

        publication = ArtifactService(self._engine).publish(
            artifact_type="v022_security_market_quality_report",
            artifact_key=f"v022_security_market_quality_report__{QUALITY_KEY}",
            version_number=PUBLICATION_VERSION,
            semantic_payload=document,
            content_payload=document,
            dependencies=(
                DependencyInput(dataset_artifact, "market_dataset", 0),
                DependencyInput(imported.artifact_id, "external_import_manifest", 1),
                DependencyInput(calendar_artifact, "calendar_version", 2),
            ),
            reason="publish locked exact20 ETF Quality binding",
            draft_writer=write,
            deterministic_artifact_id=True,
        )
        return report_id, publication.artifact_id, fingerprint

    def _publish_universe(
        self,
        members: tuple[dict[str, Any], ...],
        identities: dict[str, tuple[uuid.UUID, uuid.UUID]],
        import_artifact: uuid.UUID,
        created_by: str,
    ) -> HistoricalSp500UniversePublication:
        ordered_dates = sorted({date.fromisoformat(item["listing_date"]) for item in members})
        snapshots = []
        for ordinal, effective in enumerate(ordered_dates, start=2):
            active = tuple(
                item["symbol"]
                for item in members
                if date.fromisoformat(item["listing_date"]) <= effective
            )
            snapshots.append(
                HistoricalMembershipSnapshot(
                    effective,
                    ordinal,
                    active,
                    evidence_status="confirmed",
                    reason_code="exact20_actual_listing_lineage",
                )
            )
        snapshots.append(
            HistoricalMembershipSnapshot(
                EVALUATION_END,
                len(snapshots) + 2,
                tuple(item["symbol"] for item in members),
                evidence_status="confirmed",
                reason_code="exact20_frozen_membership_reaffirmed",
            )
        )
        return HistoricalSp500UniversePublicationService(self._engine).publish(
            HistoricalSp500UniverseSpec(
                external_import_manifest_artifact_id=import_artifact,
                source_object_logical_key=f"manifest/{self._manifest_path.name}",
                universe_key=UNIVERSE_KEY,
                version_number=PUBLICATION_VERSION,
                methodology_key=METHODOLOGY_KEY,
                methodology_version=PUBLICATION_VERSION,
                research_tier="rankable_research",
                snapshots=tuple(snapshots),
                mappings=tuple(
                    MembershipSecurityMapping(
                        item["symbol"],
                        identities[item["symbol"]][0],
                        valid_from=date.fromisoformat(item["listing_date"]),
                    )
                    for item in members
                ),
                data_cutoff_at=datetime(2026, 8, 24, tzinfo=UTC),
                published_at=datetime(2026, 8, 24, tzinfo=UTC),
                created_by=created_by,
                deterministic_artifact_id=True,
            )
        )

    def _publish_cohorts(
        self,
        history_id: uuid.UUID,
        dataset_id: uuid.UUID,
        quality_id: uuid.UUID,
        created_by: str,
    ) -> dict[str, uuid.UUID]:
        service = EvaluationCohortPublicationService(self._engine)
        result: dict[str, uuid.UUID] = {}
        for frequency, key in (("weekly", WEEKLY_COHORT_KEY), ("monthly", MONTHLY_COHORT_KEY)):
            publication = service.publish(
                EvaluationCohortSpec(
                    cohort_key=key,
                    version_number=PUBLICATION_VERSION,
                    research_tier="rankable_research",
                    frequency=cast(Any, frequency),
                    universe_history_id=history_id,
                    dataset_publication_id=dataset_id,
                    benchmark_dataset_publication_id=dataset_id,
                    security_market_quality_report_id=quality_id,
                    calendar_version_id=CALENDAR_VERSION_ID,
                    warmup_start=WARMUP_START,
                    evaluation_start=EVALUATION_START,
                    evaluation_end=EVALUATION_END,
                    cost_bps_per_side=Decimal("5"),
                    created_by=created_by,
                    deterministic_artifact_id=True,
                )
            )
            result[frequency] = publication.evaluation_cohort_version_id
        return result

    def _publish_registry(
        self,
        base: RowMapping,
        members: tuple[dict[str, Any], ...],
        identity_artifact: uuid.UUID,
        dataset_artifact: uuid.UUID,
        gate_artifact: uuid.UUID,
        weekly_runtime_artifact: uuid.UUID,
        monthly_runtime_artifact: uuid.UUID,
        created_by: str,
    ) -> tuple[uuid.UUID, str]:
        with self._engine.connect() as connection:
            categories = (
                connection.execute(
                    text(
                        "SELECT * FROM catalog.asset_category "
                        "WHERE asset_registry_release_id=:id ORDER BY ordinal"
                    ),
                    {"id": base["asset_registry_release_id"]},
                )
                .mappings()
                .all()
            )
            profiles = (
                connection.execute(
                    text(
                        "SELECT * FROM catalog.security_profile "
                        "WHERE asset_registry_release_id=:id ORDER BY ordinal"
                    ),
                    {"id": base["asset_registry_release_id"]},
                )
                .mappings()
                .all()
            )
            sets = (
                connection.execute(
                    text(
                        "SELECT * FROM catalog.asset_set_definition "
                        "WHERE asset_registry_release_id=:id ORDER BY set_key"
                    ),
                    {"id": base["asset_registry_release_id"]},
                )
                .mappings()
                .all()
            )
            set_members = (
                connection.execute(
                    text(
                        "SELECT member.* FROM catalog.asset_set_member member JOIN "
                        "catalog.asset_set_definition definition ON "
                        "definition.asset_set_definition_id=member.asset_set_definition_id "
                        "WHERE definition.asset_registry_release_id=:id "
                        "ORDER BY definition.set_key,member.ordinal"
                    ),
                    {"id": base["asset_registry_release_id"]},
                )
                .mappings()
                .all()
            )
        release_id = uuid.uuid5(uuid.NAMESPACE_URL, "bird:v0.23:asset-registry:0.23.4:semantic-v2")
        exact_ids = tuple(uuid.UUID(item["security_id"]) for item in members)
        document = {
            "contract_version": "v0.23.etf_exact20_asset_registry.v1",
            "base_release_id": str(base["asset_registry_release_id"]),
            "base_catalog_version": base["catalog_version"],
            "catalog_version": REGISTRY_CATALOG_VERSION,
            "asset_context_class": "etf",
            "exact_set_key": ASSET_SET_KEY,
            "exact_security_ids": [str(item) for item in exact_ids],
        }

        def write(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    "INSERT INTO catalog.asset_registry_release "
                    "(asset_registry_release_id,artifact_id,release_key,"
                    "version_number,catalog_version,as_of_date) "
                    "VALUES (:id,:artifact,:key,:version,:catalog,:as_of)"
                ),
                {
                    "id": release_id,
                    "artifact": artifact_id,
                    "key": REGISTRY_KEY,
                    "version": REGISTRY_VERSION_NUMBER,
                    "catalog": REGISTRY_CATALOG_VERSION,
                    "as_of": EVALUATION_END,
                },
            )
            category_map: dict[uuid.UUID, uuid.UUID] = {}
            for category in categories:
                new_id = uuid.uuid5(release_id, f"category:{category['category_key']}")
                category_map[cast(uuid.UUID, category["asset_category_id"])] = new_id
                connection.execute(
                    text(
                        "INSERT INTO catalog.asset_category "
                        "(asset_category_id,asset_registry_release_id,"
                        "category_key,name,description,ordinal) "
                        "VALUES (:id,:release,:key,:name,:description,:ordinal)"
                    ),
                    {
                        "id": new_id,
                        "release": release_id,
                        "key": category["category_key"],
                        "name": category["name"],
                        "description": category["description"],
                        "ordinal": category["ordinal"],
                    },
                )
            for profile in profiles:
                connection.execute(
                    text(
                        "INSERT INTO catalog.security_profile "
                        "(security_profile_id,asset_registry_release_id,security_id,asset_category_id,"
                        "symbol,aliases,asset_class,instrument_type,tradability,venue_mic,calendar_key,"
                        "tags,maturity,target_maturity,missing_requirements,"
                        "search_document,ordinal) "
                        "VALUES (:id,:release,:security,:category,:symbol,CAST(:aliases AS jsonb),"
                        ":asset_class,:instrument_type,:tradability,:venue_mic,:calendar_key,"
                        "CAST(:tags AS jsonb),:maturity,:target_maturity,CAST(:missing AS jsonb),"
                        ":search,:ordinal)"
                    ),
                    {
                        "id": uuid.uuid5(release_id, f"profile:{profile['security_id']}"),
                        "release": release_id,
                        "security": profile["security_id"],
                        "category": category_map[profile["asset_category_id"]],
                        "symbol": profile["symbol"],
                        "aliases": _json(profile["aliases"]),
                        "asset_class": profile["asset_class"],
                        "instrument_type": profile["instrument_type"],
                        "tradability": profile["tradability"],
                        "venue_mic": profile["venue_mic"],
                        "calendar_key": profile["calendar_key"],
                        "tags": _json(profile["tags"]),
                        "maturity": profile["maturity"],
                        "target_maturity": profile["target_maturity"],
                        "missing": _json(profile["missing_requirements"]),
                        "search": profile["search_document"],
                        "ordinal": profile["ordinal"],
                    },
                )
            definition_map: dict[uuid.UUID, uuid.UUID] = {}
            for definition in sets:
                new_id = uuid.uuid5(release_id, f"set:{definition['set_key']}")
                definition_map[definition["asset_set_definition_id"]] = new_id
                connection.execute(
                    text(
                        "INSERT INTO catalog.asset_set_definition "
                        "(asset_set_definition_id,asset_registry_release_id,set_key,name,set_type,"
                        "maturity,formal_eligible,notes) VALUES "
                        "(:id,:release,:key,:name,:type,:maturity,:eligible,:notes)"
                    ),
                    {
                        "id": new_id,
                        "release": release_id,
                        "key": definition["set_key"],
                        "name": definition["name"],
                        "type": definition["set_type"],
                        "maturity": definition["maturity"],
                        "eligible": definition["formal_eligible"],
                        "notes": definition["notes"],
                    },
                )
            for member in set_members:
                connection.execute(
                    text(
                        "INSERT INTO catalog.asset_set_member "
                        "(asset_set_definition_id,security_id,ordinal) "
                        "VALUES (:set,:security,:ordinal)"
                    ),
                    {
                        "set": definition_map[member["asset_set_definition_id"]],
                        "security": member["security_id"],
                        "ordinal": member["ordinal"],
                    },
                )
            exact_set_id = uuid.uuid5(release_id, f"set:{ASSET_SET_KEY}")
            connection.execute(
                text(
                    "INSERT INTO catalog.asset_set_definition "
                    "(asset_set_definition_id,asset_registry_release_id,set_key,name,set_type,maturity,"
                    "formal_eligible,notes) VALUES (:id,:release,:key,'Exact 20 ETF','fixed',"
                    "'strategy_ready',true,'Frozen v0.23 exact20 ETF research context')"
                ),
                {"id": exact_set_id, "release": release_id, "key": ASSET_SET_KEY},
            )
            connection.execute(
                text(
                    "INSERT INTO catalog.asset_set_member "
                    "(asset_set_definition_id,security_id,ordinal) VALUES (:set,:security,:ordinal)"
                ),
                [
                    {"set": exact_set_id, "security": sid, "ordinal": ordinal}
                    for ordinal, sid in enumerate(exact_ids)
                ],
            )

        publication = ArtifactService(self._engine).publish(
            artifact_type="asset_registry_release",
            artifact_key=REGISTRY_KEY,
            version_number=REGISTRY_VERSION_NUMBER,
            semantic_payload=document,
            content_payload=document,
            dependencies=(
                DependencyInput(cast(uuid.UUID, base["artifact_id"]), "base_asset_registry", 0),
                DependencyInput(identity_artifact, "security_identity", 1),
                DependencyInput(dataset_artifact, "canonical_market_dataset", 2),
                DependencyInput(gate_artifact, "dataset_gate_assessment", 3),
                DependencyInput(weekly_runtime_artifact, "weekly_runtime", 4),
                DependencyInput(monthly_runtime_artifact, "monthly_runtime", 5),
            ),
            reason="append staging-only exact20 ETF Registry 0.23.4",
            draft_writer=write,
            deterministic_artifact_id=True,
        )
        return release_id, publication.semantic_fingerprint

    def _sessions(self) -> tuple[date, ...]:
        with self._engine.connect() as connection:
            values = tuple(
                cast(date, item)
                for item in connection.scalars(
                    text(
                        "SELECT session_date FROM catalog.calendar_session "
                        "WHERE calendar_version_id=:calendar "
                        "AND session_date BETWEEN :start AND :end "
                        "ORDER BY session_date"
                    ),
                    {"calendar": CALENDAR_VERSION_ID, "start": WARMUP_START, "end": EVALUATION_END},
                )
            )
        if len(values) != EXPECTED_SESSIONS:
            raise ValueError("formal exact20 coverage requires exactly 5407 XNYS sessions")
        return values

    def _ledger(self, history_id: uuid.UUID) -> uuid.UUID:
        with self._engine.connect() as connection:
            return cast(
                uuid.UUID,
                connection.scalar(
                    text(
                        "SELECT universe_membership_ledger_id FROM "
                        "catalog.v022_universe_history_ledger_binding "
                        "WHERE universe_history_id=:history"
                    ),
                    {"history": history_id},
                ),
            )

    def _artifact_fingerprint(self, artifact_id: uuid.UUID) -> str:
        with self._engine.connect() as connection:
            return cast(
                str,
                connection.scalar(
                    text("SELECT semantic_fingerprint FROM lineage.artifact WHERE artifact_id=:id"),
                    {"id": artifact_id},
                ),
            )

    def _validate_staging_closure(
        self,
        dataset_id: uuid.UUID,
        quality_id: uuid.UUID,
        gate_id: uuid.UUID,
        history_id: uuid.UUID,
        cohorts: dict[str, uuid.UUID],
        weekly_runtime: uuid.UUID,
        monthly_runtime: uuid.UUID,
        registry_id: uuid.UUID,
    ) -> None:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT count(*) AS rows,count(DISTINCT security.security_id) AS members,"
                        "min(bar.session_date) AS first,max(bar.session_date) AS last,"
                        "count(*) FILTER (WHERE bar.volume_raw<=0) AS bad_volume "
                        "FROM data.daily_bar bar JOIN catalog.security security "
                        "ON security.legacy_asset_id=bar.asset_id "
                        "WHERE bar.dataset_publication_id=:dataset"
                    ),
                    {"dataset": dataset_id},
                )
                .mappings()
                .one()
            )
            exact_set = connection.scalar(
                text(
                    "SELECT count(*) FROM catalog.asset_set_member member JOIN "
                    "catalog.asset_set_definition definition ON definition.asset_set_definition_id="
                    "member.asset_set_definition_id "
                    "WHERE definition.asset_registry_release_id=:registry "
                    "AND definition.set_key=:key"
                ),
                {"registry": registry_id, "key": ASSET_SET_KEY},
            )
            closure = (
                connection.execute(
                    text(
                        "SELECT gate.security_market_quality_report_id,gate.universe_history_id,"
                        "weekly.evaluation_cohort_version_id AS weekly,"
                        "monthly.evaluation_cohort_version_id AS monthly "
                        "FROM data.v022_dataset_gate_assessment gate "
                        "JOIN experiment.v022_evaluation_cohort_runtime_contract weekly "
                        "ON weekly.dataset_gate_assessment_id=gate.dataset_gate_assessment_id "
                        "JOIN experiment.v022_evaluation_cohort_runtime_contract monthly "
                        "ON monthly.dataset_gate_assessment_id=gate.dataset_gate_assessment_id "
                        "WHERE gate.dataset_gate_assessment_id=:gate "
                        "AND weekly.evaluation_cohort_runtime_contract_id=:wr "
                        "AND monthly.evaluation_cohort_runtime_contract_id=:mr"
                    ),
                    {"gate": gate_id, "wr": weekly_runtime, "mr": monthly_runtime},
                )
                .mappings()
                .one_or_none()
            )
        if (
            int(row["rows"]) != EXPECTED_ROWS
            or int(row["members"]) != 20
            or row["first"] != WARMUP_START
            or row["last"] != EVALUATION_END
            or int(row["bad_volume"]) != 0
            or exact_set != 20
            or closure is None
            or closure["security_market_quality_report_id"] != quality_id
            or closure["universe_history_id"] != history_id
            or closure["weekly"] != cohorts["weekly"]
            or closure["monthly"] != cohorts["monthly"]
        ):
            raise ValueError("exact20 staging closure validation failed")


def validate_etf_compile_context(
    *, asset_context_class: str, dataset_key: str, cohort_key: str
) -> None:
    """Fail closed before compile/submit when a stock context leaks into exact20."""

    if asset_context_class != "etf":
        raise ValueError("exact20 compile requires asset_context_class=etf")
    if dataset_key != DATASET_KEY:
        raise ValueError("exact20 compile requires the frozen ETF Dataset")
    if cohort_key not in {WEEKLY_COHORT_KEY, MONTHLY_COHORT_KEY}:
        raise ValueError("exact20 compile forbids stock/SP500 Cohort fallback")


def relational_provider_volume(canonical_row: dict[str, Any]) -> int:
    """Project only provider integer volume; never truncate implied raw volume."""

    value = Decimal(canonical_row["split_adjusted_ohlcv"]["volume"])
    if value != value.to_integral_value() or value < 0:
        raise ValueError("provider split-normalized volume must be a nonnegative integer")
    return int(value)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _json_object(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"expected JSON object: {path.name}")
    return document
