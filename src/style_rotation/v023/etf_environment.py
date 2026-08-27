from __future__ import annotations

import hashlib
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Engine, text

from style_rotation.catalog.historical_universe import (
    HistoricalMembershipSnapshot,
    HistoricalSp500UniversePublicationService,
    HistoricalSp500UniverseSpec,
    MembershipSecurityMapping,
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
)
from style_rotation.experiment.evaluation_cohort import (
    EvaluationCohortPublicationService,
    EvaluationCohortSpec,
)
from style_rotation.v022.cohort_runtime_contract import CohortRuntimeContractService
from style_rotation.v022.green_baseline_quality import (
    GreenBaselineQualitySpec,
    publish_green_baseline_quality,
)
from style_rotation.v022.market_data_closure import MarketDataClosureAuditor
from style_rotation.v023.etf_manifest import load_etf_manifest

ETF_DATASET_KEY = "us_etf_daily_market_frozen_v6_baseline"
ETF_QUALITY_KEY = f"{ETF_DATASET_KEY}__quality"
ETF_UNIVERSE_KEY = "us_common_etf_v6_fixed_representative_v1"
ETF_METHODOLOGY_KEY = "us_common_etf_v6_fixed_representative"
ETF_GATE_KEY = "etf_common_v6_research_v1"
WARMUP_START = date(2004, 12, 31)
EVALUATION_START = date(2007, 1, 3)
EVALUATION_END = date(2026, 6, 30)


@dataclass(frozen=True, slots=True)
class EtfEnvironmentPublication:
    manifest_artifact_id: uuid.UUID
    universe_history_id: uuid.UUID
    quality_report_id: uuid.UUID
    dataset_gate_assessment_id: uuid.UUID
    weekly_cohort_id: uuid.UUID
    monthly_cohort_id: uuid.UUID
    weekly_runtime_id: uuid.UUID
    monthly_runtime_id: uuid.UUID
    weekly_closure_passed: bool
    monthly_closure_passed: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class FrozenEtfEnvironmentService:
    """Append the 5-ETF v0.23 closure without modifying the frozen v6 Dataset."""

    def __init__(self, engine: Engine, *, project_root: Path) -> None:
        self._engine = engine
        self._root = project_root.resolve()

    def publish(self, *, created_by: str) -> EtfEnvironmentPublication:
        if not created_by.strip():
            raise ValueError("ETF environment publisher is required")
        manifest_path = self._root / "v0.23/manifests/us_common_etf_research_v1.json"
        policy_path = self._root / "v0.23/policies/etf_v6_exclusion_policy.v1.json"
        manifest = load_etf_manifest(manifest_path)
        frozen_symbols = tuple(item.symbol for item in manifest.members[:5])
        if frozen_symbols != ("IWF", "IWD", "IWO", "IWN", "SPY"):
            raise ValueError("ETF v6 closure must preserve the exact five frozen members")

        manifest_artifact = self._publish_manifest(manifest_path, manifest.fingerprint, created_by)
        identities = self._identities(frozen_symbols)
        universe = HistoricalSp500UniversePublicationService(self._engine).publish(
            HistoricalSp500UniverseSpec(
                external_import_manifest_artifact_id=manifest_artifact,
                source_object_logical_key=manifest_path.name,
                universe_key=ETF_UNIVERSE_KEY,
                version_number=1,
                methodology_key=ETF_METHODOLOGY_KEY,
                methodology_version=1,
                research_tier="rankable_research",
                snapshots=(
                    HistoricalMembershipSnapshot(
                        WARMUP_START,
                        2,
                        frozen_symbols,
                        evidence_status="confirmed",
                        reason_code="fixed_representative_etf_manifest",
                    ),
                    HistoricalMembershipSnapshot(
                        EVALUATION_END,
                        3,
                        frozen_symbols,
                        evidence_status="confirmed",
                        reason_code="fixed_representative_etf_manifest_reaffirmed",
                    ),
                ),
                mappings=tuple(
                    MembershipSecurityMapping(symbol, identities[symbol])
                    for symbol in frozen_symbols
                ),
                data_cutoff_at=datetime(2026, 8, 23, tzinfo=UTC),
                published_at=datetime(2026, 8, 23, tzinfo=UTC),
                created_by=created_by,
            )
        )
        dataset = self._dataset()
        quality = publish_green_baseline_quality(
            self._engine,
            GreenBaselineQualitySpec(
                dataset_publication_id=dataset["dataset_publication_id"],
                calendar_version_id=dataset["calendar_version_id"],
                exclusion_policy_path=policy_path,
                report_key=ETF_QUALITY_KEY,
                version_number=1,
                created_by=created_by,
            ),
        )
        if quality.error_count != 0 or quality.uniformly_excluded_security_count != 0:
            raise ValueError("ETF v6 Quality Report is not clean")
        quality_id = uuid.UUID(quality.quality_report_id)
        cohorts = self._publish_cohorts(
            universe.universe_history_id,
            dataset["dataset_publication_id"],
            quality_id,
            dataset["calendar_version_id"],
            created_by,
        )
        gate = DatasetGateAssessmentService(self._engine).publish(
            DatasetGateAssessmentSpec(
                dataset_publication_id=dataset["dataset_publication_id"],
                universe_membership_ledger_id=self._ledger(universe.universe_history_id),
                gate_key=ETF_GATE_KEY,
                version_number=1,
                assessed_coverage_start=WARMUP_START,
                assessed_coverage_end=EVALUATION_END,
                ranking_eligibility="rankable_research",
                product_eligibility="eligible_with_warnings",
                evidence=(DatasetGateEvidenceRef(manifest_artifact, "supporting_evidence"),),
                findings=(
                    DatasetGateFinding(
                        "historical_membership_retrospective",
                        "membership",
                        "warning",
                        "none",
                        "warning",
                        evidence_artifact_id=manifest_artifact,
                        details={"universe_kind": "fixed_representative_common_etf"},
                    ),
                    DatasetGateFinding(
                        "retrospective_price_snapshot",
                        "data_provenance",
                        "warning",
                        "none",
                        "warning",
                        evidence_artifact_id=manifest_artifact,
                        details={"usage_scope": manifest.usage_scope},
                    ),
                    DatasetGateFinding(
                        "spy_candidate_benchmark_overlap_disclosed",
                        "benchmark_calendar",
                        "notice",
                        "none",
                        "none",
                        evidence_artifact_id=manifest_artifact,
                    ),
                ),
                uniform_exclusions=(),
                created_by=created_by,
            )
        )
        runtime_service = CohortRuntimeContractService(self._engine)
        weekly_runtime = runtime_service.publish(
            evaluation_cohort_version_id=cohorts["weekly"],
            dataset_gate_assessment_id=gate.dataset_gate_assessment_id,
            created_by=created_by,
        )
        monthly_runtime = runtime_service.publish(
            evaluation_cohort_version_id=cohorts["monthly"],
            dataset_gate_assessment_id=gate.dataset_gate_assessment_id,
            created_by=created_by,
        )
        auditor = MarketDataClosureAuditor(self._engine)
        weekly_closure = auditor.audit(
            dataset_publication_id=dataset["dataset_publication_id"],
            evaluation_cohort_version_id=cohorts["weekly"],
        )
        monthly_closure = auditor.audit(
            dataset_publication_id=dataset["dataset_publication_id"],
            evaluation_cohort_version_id=cohorts["monthly"],
        )
        if not weekly_closure.passed or not monthly_closure.passed:
            raise ValueError("ETF weekly/monthly market-data closure did not pass")
        return EtfEnvironmentPublication(
            manifest_artifact,
            universe.universe_history_id,
            quality_id,
            gate.dataset_gate_assessment_id,
            cohorts["weekly"],
            cohorts["monthly"],
            weekly_runtime.evaluation_cohort_runtime_contract_id,
            monthly_runtime.evaluation_cohort_runtime_contract_id,
            weekly_closure.passed,
            monthly_closure.passed,
        )

    def _publish_manifest(self, path: Path, fingerprint: str, created_by: str) -> uuid.UUID:
        payload = path.read_bytes()
        content_sha256 = hashlib.sha256(payload).hexdigest()
        publication = ExternalImportManifestService(self._engine).publish(
            ExternalImportManifestSpec(
                manifest_key="v023_us_common_etf_research_v1",
                version_number=1,
                source_project_key="migratory_bird",
                source_release_key=fingerprint,
                objects=(
                    ExternalImportObjectSpec(
                        object_role="universe_manifest",
                        logical_key=path.name,
                        media_type="application/json",
                        content_sha256=content_sha256,
                        size_bytes=len(payload),
                        source_uri=f"content:sha256/{content_sha256}",
                        license_key="internal_research_manifest_v1",
                        provenance_status="verified",
                        usage_scope="local_research",
                        metadata={"contract_version": "v0.23.etf_common_manifest.v1"},
                    ),
                ),
                created_by=created_by,
            )
        )
        return publication.artifact_id

    def _dataset(self) -> dict[str, uuid.UUID]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT publication.dataset_publication_id,
                           publication.calendar_version_id
                      FROM data.dataset_publication publication
                      JOIN lineage.artifact artifact
                        ON artifact.artifact_id=publication.artifact_id
                     WHERE publication.dataset_key=:key
                       AND publication.version_number=1
                       AND publication.coverage_start=:start
                       AND publication.coverage_end=:end
                       AND artifact.status='published'
                    """
                ),
                {"key": ETF_DATASET_KEY, "start": WARMUP_START, "end": EVALUATION_END},
            ).mappings().all()
        if len(rows) != 1:
            raise ValueError("Exact read-only ETF v6 Dataset was not found")
        return cast(dict[str, uuid.UUID], dict(rows[0]))

    def _identities(self, symbols: tuple[str, ...]) -> dict[str, uuid.UUID]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT profile.symbol,security.security_id
                      FROM catalog.security security
                      JOIN catalog.security_profile profile
                        ON profile.security_id=security.security_id
                      JOIN catalog.asset_registry_release release
                        ON release.asset_registry_release_id=
                           profile.asset_registry_release_id
                      JOIN lineage.artifact artifact
                        ON artifact.artifact_id=release.artifact_id
                     WHERE profile.symbol=ANY(:symbols)
                       AND profile.instrument_type='ETF'
                       AND profile.tradability='tradable'
                       AND artifact.status='published'
                    """
                ),
                {"symbols": list(symbols)},
            ).all()
        result = {str(symbol): cast(uuid.UUID, security_id) for symbol, security_id in rows}
        if len(rows) != len(symbols) or set(result) != set(symbols):
            raise ValueError("ETF v6 Security identity is incomplete or ambiguous")
        return result

    def _ledger(self, universe_history_id: uuid.UUID) -> uuid.UUID:
        with self._engine.connect() as connection:
            value = connection.execute(
                text(
                    """
                    SELECT binding.universe_membership_ledger_id
                      FROM catalog.v022_universe_history_ledger_binding binding
                     WHERE binding.universe_history_id=:history
                    """
                ),
                {"history": universe_history_id},
            ).scalar_one()
        return cast(uuid.UUID, value)

    def _publish_cohorts(
        self,
        universe_history_id: uuid.UUID,
        dataset_publication_id: uuid.UUID,
        quality_report_id: uuid.UUID,
        calendar_version_id: uuid.UUID,
        created_by: str,
    ) -> dict[str, uuid.UUID]:
        service = EvaluationCohortPublicationService(self._engine)
        result: dict[str, uuid.UUID] = {}
        for frequency in ("weekly", "monthly"):
            publication = service.publish(
                EvaluationCohortSpec(
                    cohort_key=f"etf_common_v6_2007_2026_{frequency}_v1",
                    version_number=1,
                    research_tier="rankable_research",
                    frequency=cast(Any, frequency),
                    universe_history_id=universe_history_id,
                    dataset_publication_id=dataset_publication_id,
                    benchmark_dataset_publication_id=dataset_publication_id,
                    security_market_quality_report_id=quality_report_id,
                    calendar_version_id=calendar_version_id,
                    warmup_start=WARMUP_START,
                    evaluation_start=EVALUATION_START,
                    evaluation_end=EVALUATION_END,
                    cost_bps_per_side=Decimal("5"),
                    created_by=created_by,
                )
            )
            result[frequency] = publication.evaluation_cohort_version_id
        return result
