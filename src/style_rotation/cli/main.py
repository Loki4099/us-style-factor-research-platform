from __future__ import annotations

import argparse
import json
import logging
import sys
import uuid
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import NoReturn

from sqlalchemy import Engine, text

from style_rotation import __version__
from style_rotation.api.actor_context import TrustedLocalActorContext, require_actor_role
from style_rotation.architecture import DOMAIN_BOUNDARIES
from style_rotation.catalog.asset_registry import publish_asset_identities, publish_asset_registry
from style_rotation.catalog.bootstrap import publish_catalogs
from style_rotation.catalog.eligibility import EligibilityPublicationService
from style_rotation.catalog.scope import publish_research_scope
from style_rotation.cli.v022_shadow_worker import (
    configure_parser as _configure_v022_shadow_worker,
)
from style_rotation.cli.v022_shadow_worker import (
    run_parsed as _run_v022_shadow_worker,
)
from style_rotation.config.settings import get_settings
from style_rotation.data.acquisition import SourceAcquisitionService
from style_rotation.data.bundle import (
    ReservePublicationService,
    publish_data_bundle,
    publish_reserve_model,
)
from style_rotation.data.calendar import CalendarPublicationService, XNYSCalendarGenerator
from style_rotation.data.forward_return_engine import (
    build_forward_return_engine_spec,
    publish_forward_return_engine,
)
from style_rotation.data.forward_return_publication import (
    ForwardReturnDatasetPublicationService,
    publish_forward_return_catalog,
)
from style_rotation.data.providers.snapshots import (
    FredCsvSnapshotAdapter,
    YahooYFinanceSnapshotAdapter,
)
from style_rotation.data.publication import CanonicalDataPublicationService
from style_rotation.data.service import publish_data_contracts
from style_rotation.experiment.benchmark_engine import (
    build_benchmark_target_engine_spec,
    publish_benchmark_target_engine,
)
from style_rotation.experiment.benchmark_publication import (
    BenchmarkTargetPublicationService,
    publish_benchmark_catalog,
)
from style_rotation.experiment.comparison import (
    publish_comparison_cohort,
    publish_warmup_policy,
)
from style_rotation.experiment.cost_publication import (
    NetCostPathPublicationService,
    publish_cost_catalog,
)
from style_rotation.experiment.engine import (
    build_accounting_engine_spec,
    publish_accounting_engine,
)
from style_rotation.experiment.execution import ExperimentExecutionService
from style_rotation.experiment.orchestration_engine import (
    build_orchestration_engine_spec,
    publish_orchestration_engine,
)
from style_rotation.experiment.performance_engine import (
    build_performance_engine_spec,
    publish_performance_engine,
)
from style_rotation.experiment.performance_publication import (
    publish_performance_metric_catalog,
)
from style_rotation.experiment.publication import GrossPathPublicationService
from style_rotation.experiment.release import (
    FORMAL_COSTS_BPS,
    FORMAL_INTERVALS,
    build_release_cells,
    run_release_suite,
)
from style_rotation.experiment.suite_publication import (
    ExperimentCellRequest,
    publish_experiment_suite,
)
from style_rotation.factor.diagnostic_publication import FactorDiagnosticPublicationService
from style_rotation.factor.engine import (
    build_factor_diagnostic_engine_spec,
    build_factor_engine_spec,
    publish_factor_diagnostic_engine,
    publish_factor_engine,
)
from style_rotation.factor.publication import FactorDatasetPublicationService
from style_rotation.factor.service import publish_factor_catalog
from style_rotation.lineage.service import ArtifactService
from style_rotation.model.diagnostic_publication import ModelDiagnosticPublicationService
from style_rotation.model.engine import (
    build_model_engine_spec,
    build_model_evaluation_engine_spec,
    publish_model_engine,
    publish_model_evaluation_engine,
)
from style_rotation.model.publication import ModelDatasetPublicationService
from style_rotation.model.service import publish_model_catalog
from style_rotation.ops.backup import BackupService
from style_rotation.ops.idempotency import CommandIdempotencyService
from style_rotation.ops.maintenance import prune_latest_non_product_suites
from style_rotation.ops.v021_execution import build_v021_worker
from style_rotation.ops.worker import WorkerOutcome, run_persistent_worker
from style_rotation.persistence.database import database_status, reset_database, upgrade_database
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.product.monitoring_service import MonitoringScheduler
from style_rotation.product.v021_monitoring import build_v021_monitoring_worker
from style_rotation.signal.diagnostic_engine import (
    build_signal_evaluation_engine_spec,
    publish_signal_evaluation_engine,
)
from style_rotation.signal.diagnostic_publication import SignalDiagnosticPublicationService
from style_rotation.signal.engine import build_signal_engine_spec, publish_signal_engine
from style_rotation.signal.export_jobs import SignalResearchExportWorker
from style_rotation.signal.publication import SignalDatasetPublicationService
from style_rotation.signal.service import publish_signal_catalog
from style_rotation.storage.maintenance import (
    CacheMaintenancePolicy,
    StorageMaintenanceService,
)
from style_rotation.strategy.engine import (
    build_strategy_target_engine_spec,
    publish_strategy_target_engine,
)
from style_rotation.strategy.grid import publish_strategy_target_grid
from style_rotation.strategy.product_service import publish_strategy_product
from style_rotation.strategy.service import publish_strategy_catalog
from style_rotation.strategy.target_publication import StrategyTargetPublicationService
from style_rotation.v022.object_backup import StrongObjectBackupService
from style_rotation.v022.operations_probes import OperationsSLOProbeService
from style_rotation.v022.operations_slo import OperationsReadinessService
from style_rotation.v022.payload_runtime import LocalPayloadObjectStore
from style_rotation.v022.recovery_drill import RestoreDrillService, RollbackDrillService
from style_rotation.v022.release_control import ReleaseControlService, TransitionTarget
from style_rotation.v023.aggregation_v2 import (
    AggregationV2CompileRequest,
    publish_aggregation_v2_catalog,
    publish_compiled_aggregation_v2,
)
from style_rotation.v023.context_reference_assets import publish_context_reference_assets
from style_rotation.v023.daily_refresh import RefreshScopeSnapshot, plan_incremental_refresh
from style_rotation.v023.daily_refresh_contracts import load_daily_refresh_policy
from style_rotation.v023.daily_refresh_status import (
    daily_refresh_status,
    json_safe_refresh_status,
)
from style_rotation.v023.factor_library_api import FeaturePackCompileRequest
from style_rotation.v023.processing_diagnostic_jobs import (
    ProcessingDiagnosticJobService,
    ProcessingDiagnosticWorker,
)
from style_rotation.v023.processing_diagnostic_processor import (
    ProcessingDiagnosticProcessor,
)
from style_rotation.v023.publication import (
    publication_result_document,
    publish_compiled_feature_selection,
    publish_compiled_signal_view,
    publish_factor_library_and_packs,
    publish_factor_materialization_manifest,
)
from style_rotation.v023.signal_views import SignalViewCompileRequest
from style_rotation.workspace.catalog import publish_component_catalog
from style_rotation.workspace.release_gates import ReleaseGateEvidenceService

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PlannedCommand:
    key: str
    summary: str
    delivery_milestone: str


PLANNED_COMMANDS = (
    PlannedCommand("bootstrap", "Publish versioned research catalogs", "M1C"),
    PlannedCommand("data", "Ingest, validate, and publish market data", "M2"),
    PlannedCommand("factor", "Calculate and publish factor datasets", "M3"),
    PlannedCommand("signal", "Calculate and publish signal datasets", "M4"),
    PlannedCommand("model", "Calculate and publish model datasets", "M5"),
    PlannedCommand("strategy", "Generate strategy products and target paths", "M6"),
    PlannedCommand("experiment", "Plan and run versioned experiments", "M7"),
    PlannedCommand("lineage", "Inspect artifact dependencies and manifests", "M1C"),
    PlannedCommand("artifact", "Inspect publication identity and status", "M1C"),
    PlannedCommand("backup", "Create and verify database backups", "M9"),
    PlannedCommand("api", "Run the local read-only API and application", "M1D"),
)


def _planned(command: PlannedCommand) -> int:
    print(
        f"'{command.key}' is registered but not implemented; "
        f"delivery milestone: {command.delivery_milestone}.",
        file=sys.stderr,
    )
    return 2


def _show_modules(as_json: bool) -> int:
    if as_json:
        print(json.dumps([asdict(item) for item in DOMAIN_BOUNDARIES], indent=2))
        return 0
    for boundary in DOMAIN_BOUNDARIES:
        upstream = ",".join(boundary.upstream) if boundary.upstream else "-"
        print(
            f"{boundary.key:10} milestone={boundary.delivery_milestone:3} "
            f"upstream={upstream} purpose={boundary.purpose}"
        )
    return 0


def _db_status(as_json: bool) -> int:
    status = database_status(get_settings().database_url)
    if as_json:
        print(json.dumps(status.to_dict(), indent=2))
    else:
        revision = status.current_revision or "unversioned"
        print(f"database={status.database_name} revision={revision}")
        print(f"schemas={','.join(status.present_schemas) or '-'}")
        print(f"missing={','.join(status.missing_schemas) or '-'}")
    return 0


def _require_cli_operator() -> str:
    settings = get_settings()
    return require_actor_role(
        TrustedLocalActorContext(
            actor_key=settings.api_actor_key,
            operator_enabled=settings.api_operator_enabled,
        ),
        required_role="operator",
    )


def _db_upgrade() -> int:
    _require_cli_operator()
    settings = get_settings()
    upgrade_database(settings.database_url)
    return _db_status(as_json=False)


def _db_reset(confirmation: str) -> int:
    _require_cli_operator()
    settings = get_settings()
    reset_database(settings.database_url, confirmation, settings.environment)
    return _db_status(as_json=False)


def _backup_create(output: str, git_commit: str, docker_service: str | None) -> int:
    _require_cli_operator()
    settings = get_settings()
    result = BackupService(
        create_postgres_engine(settings.database_url), settings.database_url
    ).create(Path(output), git_commit=git_commit, docker_service=docker_service)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _backup_restore_test(backup_record_id: str, docker_service: str) -> int:
    _require_cli_operator()
    settings = get_settings()
    result = BackupService(
        create_postgres_engine(settings.database_url), settings.database_url
    ).restore_test(uuid.UUID(backup_record_id), docker_service=docker_service)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _backup_object_create(
    backup_record_id: str,
    bundle_root: str,
    object_root: str | None,
) -> int:
    _require_cli_operator()
    settings = get_settings()
    service = StrongObjectBackupService(
        create_postgres_engine(settings.database_url),
        Path(object_root or settings.v022_payload_directory),
    )
    result = service.create(
        Path(bundle_root),
        backup_record_id=uuid.UUID(backup_record_id),
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _backup_object_restore(
    bundle_root: str,
    restored_object_root: str,
    object_root: str | None,
) -> int:
    _require_cli_operator()
    settings = get_settings()
    service = StrongObjectBackupService(
        create_postgres_engine(settings.database_url),
        Path(object_root or settings.v022_payload_directory),
    )
    result = service.restore(Path(bundle_root), Path(restored_object_root))
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _backup_restore_joint(
    backup_record_id: str,
    docker_service: str,
    bundle_root: str,
    restored_object_root: str,
    object_root: str | None,
) -> int:
    _require_cli_operator()
    settings = get_settings()
    backup_id = uuid.UUID(backup_record_id)
    engine = create_postgres_engine(settings.database_url)
    object_service = StrongObjectBackupService(
        engine,
        Path(object_root or settings.v022_payload_directory),
    )
    started_at = datetime.now(UTC)
    object_restore = object_service.restore(
        Path(bundle_root),
        Path(restored_object_root),
    )
    database_restore = BackupService(engine, settings.database_url).restore_test(
        backup_id,
        docker_service=docker_service,
        restored_database_verifier=lambda restored_database_url: (
            object_service.verify_against_database(
                bundle_root=Path(bundle_root),
                restored_database_url=restored_database_url,
                restored_object_root=Path(restored_object_root),
            )
        ),
    )
    completed_at = datetime.now(UTC)
    evidence = RestoreDrillService(engine).publish_restored_store(
        backup_record_id=backup_id,
        restored_object_store=LocalPayloadObjectStore(Path(restored_object_root)),
        started_at=started_at,
        completed_at=completed_at,
    )
    print(
        json.dumps(
            {
                "database_restore": database_restore.to_dict(),
                "object_restore": object_restore.to_dict(),
                "restore_evidence": asdict(evidence),
            },
            indent=2,
            ensure_ascii=False,
            default=str,
        )
    )
    return 0


def _recovery_publish_restore_evidence(
    backup_record_id: str,
    restored_object_root: str,
    started_at: datetime,
    completed_at: datetime,
) -> int:
    _require_cli_operator()
    result = RestoreDrillService(
        create_postgres_engine(get_settings().database_url)
    ).publish_restored_store(
        backup_record_id=uuid.UUID(backup_record_id),
        restored_object_store=LocalPayloadObjectStore(Path(restored_object_root)),
        started_at=started_at,
        completed_at=completed_at,
    )
    print(json.dumps(asdict(result), indent=2, ensure_ascii=False, default=str))
    return 0


def _recovery_publish_rollback_evidence(
    rollback_transition_artifact_id: str,
    v021_artifact_id: str,
    replay_command_name: str,
    replay_idempotency_key: str,
    replay_request_file: str,
    completed_at: datetime,
) -> int:
    _require_cli_operator()
    replay_request = json.loads(Path(replay_request_file).read_text(encoding="utf-8"))
    if not isinstance(replay_request, dict):
        raise ValueError("Pinned replay request must be a JSON object")
    result = RollbackDrillService(
        create_postgres_engine(get_settings().database_url)
    ).publish_verified(
        rollback_transition_artifact_id=uuid.UUID(rollback_transition_artifact_id),
        v021_artifact_id=uuid.UUID(v021_artifact_id),
        replay_command_name=replay_command_name,
        replay_idempotency_key=uuid.UUID(replay_idempotency_key),
        replay_request=replay_request,
        completed_at=completed_at,
    )
    print(json.dumps(asdict(result), indent=2, ensure_ascii=False, default=str))
    return 0


def _recovery_release_preflight(
    target: TransitionTarget,
    evidence_items: tuple[str, ...],
    incident_file: str | None,
) -> int:
    _require_cli_operator()
    evidence = _parse_release_evidence(evidence_items)
    incident = _load_incident_document(incident_file)
    report = ReleaseControlService(
        create_postgres_engine(get_settings().database_url)
    ).preflight(target=target, gate_evidence=evidence, incident=incident)
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
    return 0 if report.ready else 2


def _parse_release_evidence(evidence_items: tuple[str, ...]) -> dict[str, uuid.UUID]:
    evidence: dict[str, uuid.UUID] = {}
    for item in evidence_items:
        key, separator, value = item.partition("=")
        if not separator or not key or key in evidence:
            raise ValueError("Evidence must use unique KEY=ARTIFACT_UUID entries")
        evidence[key] = uuid.UUID(value)
    return evidence


def _load_incident_document(incident_file: str | None) -> dict[str, object]:
    incident: dict[str, object] = {}
    if incident_file:
        loaded = json.loads(Path(incident_file).read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise ValueError("Release incident document must be a JSON object")
        incident = loaded
    return incident


def _recovery_release_transition(
    target: TransitionTarget,
    reason_code: str,
    reason: str,
    evidence_items: tuple[str, ...],
    incident_file: str | None,
) -> int:
    actor_key = _require_cli_operator()
    evidence = _parse_release_evidence(evidence_items)
    incident = _load_incident_document(incident_file)
    service = ReleaseControlService(create_postgres_engine(get_settings().database_url))
    preflight = service.preflight(
        target=target,
        gate_evidence=evidence,
        incident=incident,
    )
    if not preflight.ready:
        raise ValueError(
            "Release preflight blocked transition: "
            + "; ".join(preflight.blocker_details)
        )
    result = service.transition(
        target=target,
        reason_code=reason_code,
        reason=reason,
        requested_by=actor_key,
        gate_evidence=evidence,
        incident=incident,
    )
    print(json.dumps(asdict(result), indent=2, ensure_ascii=False, default=str))
    return 0


def _storage_retention_dry_run(
    cache_ttl_days: int,
    cache_quota_gib: int,
    retain_suite_ids: tuple[str, ...],
) -> int:
    """Print a read-only retention inventory; never delete or archive data."""

    if cache_ttl_days < 1:
        raise ValueError("cache-ttl-days must be positive")
    if cache_quota_gib < 0:
        raise ValueError("cache-quota-gib cannot be negative")
    service = StorageMaintenanceService(
        create_postgres_engine(get_settings().database_url)
    )
    plan = service.dry_run(
        policy=CacheMaintenancePolicy(
            ttl=timedelta(days=cache_ttl_days),
            quota_bytes=cache_quota_gib * 1024**3,
        ),
        retain_suite_ids=tuple(uuid.UUID(value) for value in retain_suite_ids),
    )
    print(json.dumps(plan.summary(), indent=2, ensure_ascii=False))
    return 0


def _idempotency_pending(limit: int) -> int:
    service = CommandIdempotencyService(
        create_postgres_engine(get_settings().database_url)
    )
    print(
        json.dumps(
            service.pending_audit(limit=limit),
            indent=2,
            ensure_ascii=False,
            default=str,
        )
    )
    return 0


def _idempotency_repair_response(
    command_name: str,
    idempotency_key: str,
    request_fingerprint: str,
    response_file: str,
    confirmation: str,
) -> int:
    _require_cli_operator()
    if confirmation != "OUTCOME_AUDITED":
        raise ValueError("Repair requires --confirm-outcome-audited OUTCOME_AUDITED")
    payload = json.loads(Path(response_file).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Idempotency repair response must be a JSON object")
    service = CommandIdempotencyService(
        create_postgres_engine(get_settings().database_url)
    )
    result = service.repair_response(
        command_name=command_name,
        idempotency_key=uuid.UUID(idempotency_key),
        expected_request_fingerprint=request_fingerprint,
        response=payload,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    return 0


def _artifact_service() -> ArtifactService:
    return ArtifactService(create_postgres_engine(get_settings().database_url))


def _print_worker_outcome(outcome: WorkerOutcome) -> None:
    print(
        json.dumps(
            {
                "work_item_id": str(outcome.work_item_id),
                "status": outcome.status,
                "result_artifact_id": (
                    str(outcome.result_artifact_id) if outcome.result_artifact_id else None
                ),
            }
        ),
        flush=True,
    )


def _run_experiment_retention(engine: Engine) -> None:
    try:
        deleted = prune_latest_non_product_suites(engine)
        if deleted:
            LOGGER.info("Pruned %s superseded experiment Suite(s)", deleted)
    except Exception:
        LOGGER.exception("Deferred experiment retention pass failed")


def _experiment_run_v021_worker(
    worker_id: str, max_items: int, forever: bool = False, poll_seconds: float = 1.0
) -> int:
    if max_items < 1:
        raise ValueError("max-items must be positive")
    engine = create_postgres_engine(get_settings().database_url)
    worker = build_v021_worker(engine, worker_id=worker_id)
    if forever:
        with suppress(KeyboardInterrupt):
            run_persistent_worker(
                worker.run_once,
                poll_seconds=poll_seconds,
                on_outcome=_print_worker_outcome,
                on_idle_maintenance=lambda: _run_experiment_retention(engine),
            )
        return 0
    outcomes = []
    for _ in range(max_items):
        outcome = worker.run_once()
        outcomes.append(outcome)
        if outcome.status == "idle":
            break
    _run_experiment_retention(engine)
    print(
        json.dumps(
            [
                {
                    "work_item_id": str(item.work_item_id),
                    "status": item.status,
                    "result_artifact_id": (
                        str(item.result_artifact_id) if item.result_artifact_id else None
                    ),
                }
                for item in outcomes
            ],
            indent=2,
        )
    )
    return 0


def _product_run_v021_monitoring_worker(
    worker_id: str, max_items: int, forever: bool = False, poll_seconds: float = 1.0
) -> int:
    if max_items < 1:
        raise ValueError("max-items must be positive")
    worker = build_v021_monitoring_worker(
        create_postgres_engine(get_settings().database_url), worker_id=worker_id
    )
    if forever:
        with suppress(KeyboardInterrupt):
            run_persistent_worker(
                worker.run_once,
                poll_seconds=poll_seconds,
                on_outcome=_print_worker_outcome,
            )
        return 0
    completed = 0
    for _ in range(max_items):
        outcome = worker.run_once()
        if outcome.status == "idle":
            break
        completed += int(outcome.status == "completed")
    print(json.dumps({"processed": completed, "worker_id": worker_id}, indent=2))
    return 0


def _signal_run_research_export_worker(
    worker_id: str, max_items: int, forever: bool = False, poll_seconds: float = 1.0
) -> int:
    if max_items < 1:
        raise ValueError("max-items must be positive")
    settings = get_settings()
    worker = SignalResearchExportWorker(
        create_postgres_engine(settings.database_url),
        worker_id=worker_id,
        directory=settings.signal_export_directory,
    )
    if forever:
        with suppress(KeyboardInterrupt):
            run_persistent_worker(
                worker.run_once,
                poll_seconds=poll_seconds,
                on_outcome=_print_worker_outcome,
            )
        return 0
    outcomes = []
    for _ in range(max_items):
        outcome = worker.run_once()
        outcomes.append(outcome)
        if outcome.status == "idle":
            break
    print(
        json.dumps(
            [
                {"work_item_id": str(item.work_item_id), "status": item.status}
                for item in outcomes
            ],
            indent=2,
        )
    )
    return 0


def _product_schedule_v021_monitoring(
    data_bundle_artifact_id: str, as_of_session: date, known_at: datetime
) -> int:
    scheduler = MonitoringScheduler(create_postgres_engine(get_settings().database_url))
    work_ids = scheduler.enqueue_for_data_bundle(
        data_bundle_artifact_id=uuid.UUID(data_bundle_artifact_id),
        as_of_session=as_of_session,
        known_at=known_at,
    )
    print(json.dumps({"scheduled_work_item_ids": [str(value) for value in work_ids]}, indent=2))
    return 0


def _workspace_calibrate_v021_gates(
    comparison_context_artifact_id: str,
    version: int,
    coefficient: Decimal,
    maximum_bps: Decimal,
    defensive_basket_version: str,
) -> int:
    service = ReleaseGateEvidenceService(create_postgres_engine(get_settings().database_url))
    result = service.calibrate_comparison_context(
        comparison_context_artifact_id=uuid.UUID(comparison_context_artifact_id),
        version_number=version,
        impact_coefficient=coefficient,
        impact_maximum_bps=maximum_bps,
        defensive_basket_version=defensive_basket_version,
    )
    print(json.dumps({key: str(value) for key, value in result.items()}, indent=2))
    return 0


def _bootstrap_catalogs(catalog_directory: str) -> int:
    results = publish_catalogs(_artifact_service(), Path(catalog_directory))
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


def _bootstrap_scope(catalog_file: str) -> int:
    engine = create_postgres_engine(get_settings().database_url)
    results = publish_research_scope(engine, Path(catalog_file))
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


def _bootstrap_asset_registry(catalog_file: str) -> int:
    engine = create_postgres_engine(get_settings().database_url)
    result = publish_asset_registry(engine, Path(catalog_file))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _bootstrap_asset_identities(catalog_file: str) -> int:
    engine = create_postgres_engine(get_settings().database_url)
    result = publish_asset_identities(engine, Path(catalog_file))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _bootstrap_context_reference_assets() -> int:
    result = publish_context_reference_assets(
        create_postgres_engine(get_settings().database_url)
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _bootstrap_v023_factor_library() -> int:
    engine = create_postgres_engine(get_settings().database_url)
    library, packs = publish_factor_library_and_packs(engine)
    print(
        json.dumps(
            {
                "factor_library": publication_result_document(library),
                "feature_packs": publication_result_document(packs),
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _bootstrap_v023_aggregation_v2() -> int:
    result = publish_aggregation_v2_catalog(
        create_postgres_engine(get_settings().database_url)
    )
    print(
        json.dumps(
            publication_result_document(result),
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _publish_v023_factor_materialization(manifest_file: str) -> int:
    result = publish_factor_materialization_manifest(
        create_postgres_engine(get_settings().database_url),
        Path(manifest_file),
    )
    print(
        json.dumps(
            publication_result_document(result),
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _publish_v023_feature_selection(
    asset_type: str,
    pack_keys: tuple[str, ...],
    definition_ids: tuple[str, ...],
    broadcast_context: bool,
    materialization_artifact_ids: tuple[str, ...],
) -> int:
    request = FeaturePackCompileRequest.model_validate(
        {
            "asset_type": asset_type,
            "pack_keys": pack_keys,
            "explicit_definition_ids": definition_ids,
            "broadcast_context": broadcast_context,
        }
    )
    result = publish_compiled_feature_selection(
        create_postgres_engine(get_settings().database_url),
        request,
        materialization_artifact_ids=tuple(
            uuid.UUID(value) for value in materialization_artifact_ids
        ),
    )
    print(
        json.dumps(
            publication_result_document(result),
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _publish_v023_signal_view(
    asset_type: str,
    asset_context_fingerprint: str,
    definition_id: str,
    transform_json: tuple[str, ...],
    broadcast_context: bool,
    selection_pack_keys: tuple[str, ...],
    selection_definition_ids: tuple[str, ...],
    selection_broadcast_context: bool,
) -> int:
    signal_request = SignalViewCompileRequest.model_validate(
        {
            "definition_id": definition_id,
            "asset_type": asset_type,
            "asset_context_fingerprint": asset_context_fingerprint,
            "transforms": tuple(json.loads(item) for item in transform_json),
            "broadcast_context": broadcast_context,
        }
    )
    selection_request = FeaturePackCompileRequest.model_validate(
        {
            "asset_type": asset_type,
            "pack_keys": selection_pack_keys,
            "explicit_definition_ids": selection_definition_ids,
            "broadcast_context": selection_broadcast_context,
        }
    )
    result = publish_compiled_signal_view(
        create_postgres_engine(get_settings().database_url),
        signal_request,
        feature_selection_request=selection_request,
    )
    print(
        json.dumps(
            publication_result_document(result),
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _publish_v023_aggregation_v2(
    asset_type: str,
    family_key: str,
    target_key: str,
    training_preset_key: str,
    selection_pack_keys: tuple[str, ...],
    selection_definition_ids: tuple[str, ...],
    selection_broadcast_context: bool,
) -> int:
    request = AggregationV2CompileRequest.model_validate(
        {
            "asset_type": asset_type,
            "family_key": family_key,
            "target_key": target_key,
            "training_preset_key": training_preset_key,
        }
    )
    selection_request = FeaturePackCompileRequest.model_validate(
        {
            "asset_type": asset_type,
            "pack_keys": selection_pack_keys,
            "explicit_definition_ids": selection_definition_ids,
            "broadcast_context": selection_broadcast_context,
        }
    )
    result = publish_compiled_aggregation_v2(
        create_postgres_engine(get_settings().database_url),
        request,
        feature_selection_request=selection_request,
    )
    print(
        json.dumps(
            publication_result_document(result),
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _bootstrap_workspace_components(factor_file: str, signal_file: str, workspace_file: str) -> int:
    engine = create_postgres_engine(get_settings().database_url)
    result = publish_component_catalog(
        engine,
        factor_path=Path(factor_file),
        signal_path=Path(signal_file),
        workspace_path=Path(workspace_file),
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def _bootstrap_data_contracts(catalog_file: str) -> int:
    engine = create_postgres_engine(get_settings().database_url)
    results = publish_data_contracts(engine, Path(catalog_file))
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected an ISO date (YYYY-MM-DD)") from error


def _parse_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected an ISO datetime with timezone") from error
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("datetime must include a timezone offset")
    return parsed


def _data_refresh_dry_run(
    scope_file: str,
    target_session: date,
    watermark_items: tuple[str, ...],
) -> int:
    scope = RefreshScopeSnapshot.model_validate_json(
        Path(scope_file).read_text(encoding="utf-8")
    )
    watermarks: dict[str, date] = {}
    for item in watermark_items:
        key, separator, value = item.partition("=")
        if not separator or not key or key in watermarks:
            raise ValueError("watermarks must use unique SUBJECT_KEY=YYYY-MM-DD entries")
        watermarks[key] = date.fromisoformat(value)
    plan = plan_incremental_refresh(
        scope,
        target_session=target_session,
        watermarks=watermarks,
        policy=load_daily_refresh_policy(),
        dry_run=True,
    )
    print(plan.model_dump_json(indent=2))
    return 0


def _data_refresh_status() -> int:
    engine = create_postgres_engine(get_settings().database_url)
    try:
        document = daily_refresh_status(engine)
    finally:
        engine.dispose()
    print(
        json.dumps(
            json_safe_refresh_status(document),
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _run_v023_processing_diagnostics(worker_key: str, max_items: int) -> int:
    if not worker_key.strip() or max_items < 1:
        raise ValueError("diagnostic worker contract is invalid")
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    jobs = ProcessingDiagnosticJobService(engine)
    worker = ProcessingDiagnosticWorker(
        jobs,
        worker_key=worker_key,
        processor=ProcessingDiagnosticProcessor(
            engine,
            object_root=Path(settings.v022_payload_directory),
        ),
    )
    processed = []
    for _ in range(max_items):
        outcome = worker.run_once()
        if outcome is None:
            break
        processed.append(outcome.to_document())
    print(json.dumps({"processed": processed}, ensure_ascii=False, indent=2))
    return 0


def _data_fetch(
    start: date,
    end_inclusive: date,
    symbols: tuple[str, ...],
    skip_market: bool,
    skip_rate: bool,
    rate_series: tuple[str, ...],
    market_series_key: str,
) -> int:
    if skip_market and skip_rate:
        raise ValueError("Cannot skip both market and rate acquisition")
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    service = SourceAcquisitionService(
        engine,
        YahooYFinanceSnapshotAdapter(settings.yahoo_timeout_seconds),
        FredCsvSnapshotAdapter(settings.fred_csv_url, settings.fred_timeout_seconds),
    )
    results = service.acquire(
        symbols=symbols,
        start=start,
        end_inclusive=end_inclusive,
        include_market=not skip_market,
        include_rate=not skip_rate,
        rate_series_ids=rate_series,
        market_series_key=market_series_key,
    )
    print(json.dumps([item.to_dict() for item in results], indent=2, ensure_ascii=False))
    return 0


def _data_calendar(start: date, end_inclusive: date, version_number: int) -> int:
    generated = XNYSCalendarGenerator().generate(start, end_inclusive)
    published = CalendarPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(generated, version_number=version_number)
    payload = asdict(published)
    payload["artifact_id"] = str(published.artifact_id)
    payload["session_count"] = len(generated.sessions)
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _canonical_market(
    snapshot_artifact_ids: tuple[str, ...], calendar_artifact_id: str, version_number: int
) -> int:
    service = CanonicalDataPublicationService(create_postgres_engine(get_settings().database_url))
    result = service.publish_market(
        tuple(uuid.UUID(item) for item in snapshot_artifact_ids),
        uuid.UUID(calendar_artifact_id),
        version_number=version_number,
    )
    payload = asdict(result)
    payload["artifact_id"] = str(result.artifact_id)
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _canonical_latest_market(
    symbols: tuple[str, ...], calendar_artifact_id: str, version_number: int
) -> int:
    normalized = tuple(symbol.upper() for symbol in symbols)
    if not normalized or len(normalized) != len(set(normalized)):
        raise ValueError("Latest market symbols must be non-empty and unique")
    engine = create_postgres_engine(get_settings().database_url)
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT DISTINCT ON (upper(snapshot.request_parameters ->> 'tickers')) "
                "upper(snapshot.request_parameters ->> 'tickers') AS symbol, "
                "snapshot.artifact_id "
                "FROM data.source_snapshot snapshot "
                "JOIN data.data_series_version version ON "
                "version.data_series_version_id = snapshot.data_series_version_id "
                "JOIN data.data_series_definition definition ON "
                "definition.data_series_definition_id = version.data_series_definition_id "
                "JOIN lineage.artifact artifact ON artifact.artifact_id = snapshot.artifact_id "
                "WHERE definition.series_key = 'us_etf_daily_market' "
                "AND artifact.status = 'published' "
                "AND upper(snapshot.request_parameters ->> 'tickers') = ANY(:symbols) "
                "ORDER BY upper(snapshot.request_parameters ->> 'tickers'), "
                "snapshot.fetched_at DESC"
            ),
            {"symbols": list(normalized)},
        ).mappings()
        by_symbol = {str(row["symbol"]): row["artifact_id"] for row in rows}
    missing = sorted(set(normalized).difference(by_symbol))
    if missing:
        raise ValueError(f"Published source snapshots missing for: {', '.join(missing)}")
    service = CanonicalDataPublicationService(engine)
    result = service.publish_market(
        tuple(by_symbol[symbol] for symbol in normalized),
        uuid.UUID(calendar_artifact_id),
        version_number=version_number,
    )
    payload = asdict(result)
    payload["artifact_id"] = str(result.artifact_id)
    payload["symbol_count"] = len(normalized)
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _canonical_rate(snapshot_artifact_id: str, version_number: int) -> int:
    service = CanonicalDataPublicationService(
        create_postgres_engine(get_settings().database_url)
    )
    result = service.publish_rate(uuid.UUID(snapshot_artifact_id), version_number=version_number)
    payload = asdict(result)
    payload["artifact_id"] = str(result.artifact_id)
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _canonical_reference_market(
    snapshot_artifact_id: str, calendar_artifact_id: str, version_number: int
) -> int:
    service = CanonicalDataPublicationService(create_postgres_engine(get_settings().database_url))
    result = service.publish_reference_market(
        uuid.UUID(snapshot_artifact_id),
        uuid.UUID(calendar_artifact_id),
        version_number=version_number,
    )
    payload = asdict(result)
    payload["artifact_id"] = str(result.artifact_id)
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _bootstrap_reserve_model() -> int:
    results = publish_reserve_model(create_postgres_engine(get_settings().database_url))
    payload = []
    for result in results:
        item = asdict(result)
        item["artifact_id"] = str(result.artifact_id)
        payload.append(item)
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _factor_bootstrap(catalog_file: str) -> int:
    result = publish_factor_catalog(
        create_postgres_engine(get_settings().database_url), Path(catalog_file)
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _factor_bootstrap_engine(
    git_commit: str, dependency_lock_file: str, version_number: int
) -> int:
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before publishing a factor engine")
    spec = build_factor_engine_spec(
        git_commit,
        Path(dependency_lock_file),
        status.current_revision,
        version_number=version_number,
    )
    result = publish_factor_engine(engine, spec)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _factor_publish(
    factor_catalog_artifact_id: str,
    bundle_artifact_id: str,
    eligibility_artifact_id: str,
    engine_artifact_id: str,
) -> int:
    results = FactorDatasetPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        uuid.UUID(factor_catalog_artifact_id),
        uuid.UUID(bundle_artifact_id),
        uuid.UUID(eligibility_artifact_id),
        uuid.UUID(engine_artifact_id),
    )
    print(json.dumps([item.to_dict() for item in results], indent=2, ensure_ascii=False))
    return 0


def _factor_bootstrap_diagnostic_engine(
    git_commit: str, dependency_lock_file: str, version_number: int
) -> int:
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before publishing a diagnostic engine")
    spec = build_factor_diagnostic_engine_spec(
        git_commit,
        Path(dependency_lock_file),
        status.current_revision,
        version_number=version_number,
    )
    result = publish_factor_diagnostic_engine(engine, spec)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _factor_diagnose(
    factor_catalog_artifact_id: str,
    bundle_artifact_id: str,
    eligibility_artifact_id: str,
    factor_engine_artifact_id: str,
    diagnostic_engine_artifact_id: str,
) -> int:
    result = FactorDiagnosticPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        uuid.UUID(factor_catalog_artifact_id),
        uuid.UUID(bundle_artifact_id),
        uuid.UUID(eligibility_artifact_id),
        uuid.UUID(factor_engine_artifact_id),
        uuid.UUID(diagnostic_engine_artifact_id),
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _signal_bootstrap(catalog_file: str) -> int:
    result = publish_signal_catalog(
        create_postgres_engine(get_settings().database_url), Path(catalog_file)
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _model_bootstrap(catalog_file: str) -> int:
    result = publish_model_catalog(
        create_postgres_engine(get_settings().database_url), Path(catalog_file)
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _strategy_bootstrap(catalog_file: str) -> int:
    result = publish_strategy_catalog(
        create_postgres_engine(get_settings().database_url), Path(catalog_file)
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _strategy_publish_product(
    strategy_catalog_artifact_id: str,
    model_catalog_artifact_id: str,
    universe_artifact_id: str,
    model_specification_key: str,
    strategy_variant_key: str,
    schedule_key: str,
) -> int:
    result = publish_strategy_product(
        create_postgres_engine(get_settings().database_url),
        uuid.UUID(strategy_catalog_artifact_id),
        uuid.UUID(model_catalog_artifact_id),
        uuid.UUID(universe_artifact_id),
        model_specification_key,
        strategy_variant_key,
        schedule_key,
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _strategy_bootstrap_target_engine(
    git_commit: str, dependency_lock_file: str, version_number: int
) -> int:
    settings = get_settings()
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before publishing a Strategy Target engine")
    spec = build_strategy_target_engine_spec(
        git_commit,
        Path(dependency_lock_file),
        status.current_revision,
        version_number=version_number,
    )
    result = publish_strategy_target_engine(create_postgres_engine(settings.database_url), spec)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _strategy_publish_target(
    product_artifact_id: str,
    model_dataset_artifact_id: str,
    target_engine_artifact_id: str,
    auxiliary_signal_dataset_artifact_id: str | None,
) -> int:
    result = StrategyTargetPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        uuid.UUID(product_artifact_id),
        uuid.UUID(model_dataset_artifact_id),
        uuid.UUID(target_engine_artifact_id),
        (
            uuid.UUID(auxiliary_signal_dataset_artifact_id)
            if auxiliary_signal_dataset_artifact_id is not None
            else None
        ),
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _strategy_publish_grid(
    strategy_catalog_artifact_id: str,
    model_catalog_artifact_id: str,
    universe_artifact_id: str,
    data_bundle_artifact_id: str,
    eligibility_artifact_id: str,
    target_engine_artifact_id: str,
    auxiliary_signal_dataset_artifact_id: str,
    model_specification_keys: tuple[str, ...] | None,
    k_values: tuple[int, ...],
    frequencies: tuple[str, ...],
    required_history_start: date | None,
    required_history_end: date | None,
) -> int:
    result = publish_strategy_target_grid(
        create_postgres_engine(get_settings().database_url),
        strategy_catalog_artifact_id=uuid.UUID(strategy_catalog_artifact_id),
        model_catalog_artifact_id=uuid.UUID(model_catalog_artifact_id),
        universe_artifact_id=uuid.UUID(universe_artifact_id),
        data_bundle_artifact_id=uuid.UUID(data_bundle_artifact_id),
        eligibility_artifact_id=uuid.UUID(eligibility_artifact_id),
        target_engine_artifact_id=uuid.UUID(target_engine_artifact_id),
        auxiliary_signal_dataset_artifact_id=uuid.UUID(auxiliary_signal_dataset_artifact_id),
        model_specification_keys=model_specification_keys,
        k_values=k_values,
        frequencies=frequencies,
        required_history_start=required_history_start,
        required_history_end=required_history_end,
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _experiment_bootstrap_accounting_engine(
    git_commit: str, dependency_lock_file: str, version_number: int
) -> int:
    settings = get_settings()
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before publishing an Accounting engine")
    spec = build_accounting_engine_spec(
        git_commit,
        Path(dependency_lock_file),
        status.current_revision,
        version_number=version_number,
    )
    result = publish_accounting_engine(create_postgres_engine(settings.database_url), spec)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _experiment_publish_gross(
    target_path_artifact_id: str, accounting_engine_artifact_id: str
) -> int:
    result = GrossPathPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(uuid.UUID(target_path_artifact_id), uuid.UUID(accounting_engine_artifact_id))
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _experiment_bootstrap_cost_model(version_number: int) -> int:
    result = publish_cost_catalog(
        create_postgres_engine(get_settings().database_url), version_number=version_number
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _experiment_publish_net(gross_path_artifact_id: str, cost_scenario_artifact_id: str) -> int:
    result = NetCostPathPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(uuid.UUID(gross_path_artifact_id), uuid.UUID(cost_scenario_artifact_id))
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _experiment_bootstrap_benchmarks(version_number: int) -> int:
    result = publish_benchmark_catalog(
        create_postgres_engine(get_settings().database_url), version_number=version_number
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _experiment_bootstrap_benchmark_engine(
    git_commit: str, dependency_lock_file: str, version_number: int
) -> int:
    settings = get_settings()
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before publishing a Benchmark Target engine")
    spec = build_benchmark_target_engine_spec(
        git_commit,
        Path(dependency_lock_file),
        status.current_revision,
        version_number=version_number,
    )
    result = publish_benchmark_target_engine(create_postgres_engine(settings.database_url), spec)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _experiment_publish_benchmark_target(
    reference_target_artifact_id: str,
    benchmark_version_artifact_id: str,
    benchmark_engine_artifact_id: str,
) -> int:
    result = BenchmarkTargetPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        uuid.UUID(reference_target_artifact_id),
        uuid.UUID(benchmark_version_artifact_id),
        uuid.UUID(benchmark_engine_artifact_id),
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _experiment_run_release_cell(
    target_path_artifact_id: str,
    git_commit: str,
    dependency_lock_file: str,
    as_of_date: date,
    template_key: str,
    cost_bps: int,
    suite_key: str,
    version_number: int,
    required_warmup_observations: int,
) -> int:
    """Publish and execute one complete, reproducible experiment cell.

    This is the supported recovery path after a clean database rebuild.  It deliberately
    accepts a published Strategy Target rather than guessing which model/strategy product
    should represent the release.
    """
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before running a release experiment")
    if cost_bps not in {2, 5, 10}:
        raise ValueError("Release experiment cost must be one of 2, 5, or 10 bps")

    lock_path = Path(dependency_lock_file)
    accounting = publish_accounting_engine(
        engine,
        build_accounting_engine_spec(
            git_commit, lock_path, status.current_revision, version_number=version_number
        ),
    )
    benchmark_engine = publish_benchmark_target_engine(
        engine,
        build_benchmark_target_engine_spec(
            git_commit, lock_path, status.current_revision, version_number=version_number
        ),
    )
    performance_engine = publish_performance_engine(
        engine,
        build_performance_engine_spec(
            git_commit, lock_path, status.current_revision, version_number=version_number
        ),
    )
    orchestration_engine = publish_orchestration_engine(
        engine,
        build_orchestration_engine_spec(
            git_commit, lock_path, status.current_revision, version_number=version_number
        ),
    )
    # Cost, benchmark, and metric semantics are independent from engine/release revisions.
    # Reuse their frozen v1 identities until those definitions actually change.
    costs = publish_cost_catalog(engine, version_number=1)
    benchmarks = publish_benchmark_catalog(engine, version_number=1)
    metrics = publish_performance_metric_catalog(engine, version_number=1)
    cost = next(item for item in costs.scenarios if item.cost_bps_per_side == cost_bps)
    benchmark = next(
        item for item in benchmarks.benchmarks if item.benchmark_key == "spy_buy_and_hold"
    )

    cell = ExperimentCellRequest(
        cell_key=f"spy_{cost_bps}bps_{template_key}",
        strategy_target_artifact_id=uuid.UUID(target_path_artifact_id),
        benchmark_version_artifact_id=benchmark.version_artifact_id,
        cost_scenario_artifact_id=cost.artifact_id,
        metric_catalog_artifact_id=metrics.artifact_id,
        accounting_engine_artifact_id=accounting.artifact_id,
        benchmark_engine_artifact_id=benchmark_engine.artifact_id,
        performance_engine_artifact_id=performance_engine.artifact_id,
        template_key=template_key,  # type: ignore[arg-type]
        as_of_date=as_of_date,
    )
    suite = publish_experiment_suite(
        engine,
        suite_key=suite_key,
        name="v0.2 Release Experiment",
        description="Complete reproducible SPY-benchmarked release experiment.",
        cells=(cell,),
        version_number=version_number,
    )
    result = ExperimentExecutionService(engine).execute(
        suite.specifications[0].artifact_id, orchestration_engine.artifact_id
    )
    warmup = publish_warmup_policy(
        engine,
        required_observations=required_warmup_observations,
        version_number=version_number,
    )
    cohort = publish_comparison_cohort(
        engine,
        cohort_key=f"{suite_key}_{cost_bps}bps_{template_key}",
        name="v0.2 Release Comparison Cohort",
        description="Strict comparison context for the v0.2 release experiment.",
        warmup_policy_artifact_id=warmup.artifact_id,
        result_artifact_ids=(result.result_artifact_id,),
    )
    print(
        json.dumps(
            {
                "suite_artifact_id": str(suite.artifact_id),
                "specification_artifact_id": str(suite.specifications[0].artifact_id),
                "result_artifact_id": str(result.result_artifact_id),
                "interval_result_artifact_id": str(result.interval_result_artifact_id),
                "run_attempt_id": str(result.run_attempt_id),
                "comparison_cohort_artifact_id": str(cohort.artifact_id),
                "availability_status": result.availability_status,
                "quality_status": result.quality_status,
                "reused": result.reused,
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0


def _experiment_run_release_suite(
    target_path_artifact_ids: tuple[str, ...],
    target_engine_artifact_id: str | None,
    expected_target_count: int | None,
    git_commit: str,
    dependency_lock_file: str,
    as_of_date: date,
    template_keys: tuple[str, ...] | None,
    costs_bps: tuple[int, ...] | None,
    suite_key: str,
    version_number: int,
    required_warmup_observations: int,
    defer_cohorts: bool = False,
    workers: int = 1,
) -> int:
    """Publish and execute the formal target × cost × interval release matrix."""
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before running a release suite")
    if target_engine_artifact_id is not None:
        with engine.connect() as connection:
            selected_targets = tuple(
                str(item)
                for item in connection.execute(
                    text(
                        "SELECT target.artifact_id FROM strategy.portfolio_target_path target "
                        "JOIN ops.engine_version engine ON engine.engine_version_id = "
                        "target.engine_version_id JOIN lineage.artifact artifact ON "
                        "artifact.artifact_id = target.artifact_id AND artifact.status = "
                        "'published' WHERE engine.artifact_id = :engine ORDER BY "
                        "target.artifact_id"
                    ),
                    {"engine": uuid.UUID(target_engine_artifact_id)},
                ).scalars()
            )
        if expected_target_count is None:
            raise ValueError("Target Engine selection requires --expected-target-count")
        if len(selected_targets) != expected_target_count:
            raise ValueError(
                f"Target Engine resolved {len(selected_targets)} paths; "
                f"expected {expected_target_count}"
            )
        target_path_artifact_ids = selected_targets
    lock_path = Path(dependency_lock_file)
    accounting = publish_accounting_engine(
        engine,
        build_accounting_engine_spec(
            git_commit, lock_path, status.current_revision, version_number=version_number
        ),
    )
    benchmark_engine = publish_benchmark_target_engine(
        engine,
        build_benchmark_target_engine_spec(
            git_commit, lock_path, status.current_revision, version_number=version_number
        ),
    )
    performance_engine = publish_performance_engine(
        engine,
        build_performance_engine_spec(
            git_commit, lock_path, status.current_revision, version_number=version_number
        ),
    )
    orchestration_engine = publish_orchestration_engine(
        engine,
        build_orchestration_engine_spec(
            git_commit, lock_path, status.current_revision, version_number=version_number
        ),
    )
    # Catalog identities must not be coupled to the code-engine or suite version.
    costs = publish_cost_catalog(engine, version_number=1)
    benchmarks = publish_benchmark_catalog(engine, version_number=1)
    metrics = publish_performance_metric_catalog(engine, version_number=1)
    benchmark = next(
        item for item in benchmarks.benchmarks if item.benchmark_key == "spy_buy_and_hold"
    )
    cost_artifacts = {int(item.cost_bps_per_side): item.artifact_id for item in costs.scenarios}
    intervals = tuple(template_keys or FORMAL_INTERVALS)
    selected_costs = tuple(costs_bps or FORMAL_COSTS_BPS)
    cells = build_release_cells(
        target_path_artifact_ids=tuple(uuid.UUID(item) for item in target_path_artifact_ids),
        benchmark_version_artifact_id=benchmark.version_artifact_id,
        cost_scenario_artifacts=cost_artifacts,
        metric_catalog_artifact_id=metrics.artifact_id,
        accounting_engine_artifact_id=accounting.artifact_id,
        benchmark_engine_artifact_id=benchmark_engine.artifact_id,
        performance_engine_artifact_id=performance_engine.artifact_id,
        as_of_date=as_of_date,
        intervals=intervals,  # type: ignore[arg-type]
        costs_bps=selected_costs,
    )
    result = run_release_suite(
        engine,
        suite_key=suite_key,
        cells=cells,
        orchestration_engine_artifact_id=orchestration_engine.artifact_id,
        required_warmup_observations=required_warmup_observations,
        version_number=version_number,
        publish_cohorts=not defer_cohorts,
        max_workers=workers,
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _model_bootstrap_engine(git_commit: str, dependency_lock_file: str, version_number: int) -> int:
    settings = get_settings()
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before publishing a Model engine")
    spec = build_model_engine_spec(
        git_commit,
        Path(dependency_lock_file),
        status.current_revision,
        version_number=version_number,
    )
    result = publish_model_engine(create_postgres_engine(settings.database_url), spec)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _model_publish(
    model_catalog_artifact_id: str,
    signal_catalog_artifact_id: str,
    bundle_artifact_id: str,
    eligibility_artifact_id: str,
    signal_engine_artifact_id: str,
    model_engine_artifact_id: str,
) -> int:
    results = ModelDatasetPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        uuid.UUID(model_catalog_artifact_id),
        uuid.UUID(signal_catalog_artifact_id),
        uuid.UUID(bundle_artifact_id),
        uuid.UUID(eligibility_artifact_id),
        uuid.UUID(signal_engine_artifact_id),
        uuid.UUID(model_engine_artifact_id),
    )
    print(json.dumps([item.to_dict() for item in results], indent=2, ensure_ascii=False))
    return 0


def _model_bootstrap_evaluation_engine(
    git_commit: str, dependency_lock_file: str, version_number: int
) -> int:
    settings = get_settings()
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before publishing a Model evaluation engine")
    spec = build_model_evaluation_engine_spec(
        git_commit,
        Path(dependency_lock_file),
        status.current_revision,
        version_number=version_number,
    )
    result = publish_model_evaluation_engine(create_postgres_engine(settings.database_url), spec)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _model_evaluate(
    model_catalog_artifact_id: str,
    forward_return_artifact_id: str,
    model_engine_artifact_id: str,
    evaluation_engine_artifact_id: str,
) -> int:
    result = ModelDiagnosticPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        uuid.UUID(model_catalog_artifact_id),
        uuid.UUID(forward_return_artifact_id),
        uuid.UUID(model_engine_artifact_id),
        uuid.UUID(evaluation_engine_artifact_id),
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _signal_bootstrap_engine(
    git_commit: str, dependency_lock_file: str, version_number: int
) -> int:
    settings = get_settings()
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before publishing a signal engine")
    spec = build_signal_engine_spec(
        git_commit,
        Path(dependency_lock_file),
        status.current_revision,
        version_number=version_number,
    )
    result = publish_signal_engine(create_postgres_engine(settings.database_url), spec)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _signal_publish(
    signal_catalog_artifact_id: str,
    factor_catalog_artifact_id: str,
    bundle_artifact_id: str,
    eligibility_artifact_id: str,
    factor_engine_artifact_id: str,
    signal_engine_artifact_id: str,
) -> int:
    results = SignalDatasetPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        uuid.UUID(signal_catalog_artifact_id),
        uuid.UUID(factor_catalog_artifact_id),
        uuid.UUID(bundle_artifact_id),
        uuid.UUID(eligibility_artifact_id),
        uuid.UUID(factor_engine_artifact_id),
        uuid.UUID(signal_engine_artifact_id),
    )
    print(json.dumps([item.to_dict() for item in results], indent=2, ensure_ascii=False))
    return 0


def _signal_bootstrap_evaluation_engine(
    git_commit: str, dependency_lock_file: str, version_number: int
) -> int:
    settings = get_settings()
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before publishing an evaluation engine")
    spec = build_signal_evaluation_engine_spec(
        git_commit,
        Path(dependency_lock_file),
        status.current_revision,
        version_number=version_number,
    )
    result = publish_signal_evaluation_engine(create_postgres_engine(settings.database_url), spec)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _signal_evaluate(
    signal_catalog_artifact_id: str,
    forward_return_artifact_id: str,
    signal_engine_artifact_id: str,
    evaluation_engine_artifact_id: str,
) -> int:
    result = SignalDiagnosticPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        uuid.UUID(signal_catalog_artifact_id),
        uuid.UUID(forward_return_artifact_id),
        uuid.UUID(signal_engine_artifact_id),
        uuid.UUID(evaluation_engine_artifact_id),
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _forward_return_bootstrap(catalog_file: str) -> int:
    result = publish_forward_return_catalog(
        create_postgres_engine(get_settings().database_url), Path(catalog_file)
    )
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _forward_return_bootstrap_engine(
    git_commit: str, dependency_lock_file: str, version_number: int
) -> int:
    settings = get_settings()
    status = database_status(settings.database_url)
    if status.current_revision is None:
        raise ValueError("Database must be migrated before publishing a forward-return engine")
    spec = build_forward_return_engine_spec(
        git_commit,
        Path(dependency_lock_file),
        status.current_revision,
        version_number=version_number,
    )
    result = publish_forward_return_engine(create_postgres_engine(settings.database_url), spec)
    print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    return 0


def _forward_return_publish(
    catalog_artifact_id: str,
    universe_artifact_id: str,
    bundle_artifact_id: str,
    engine_artifact_id: str,
    start: date,
    end: date,
) -> int:
    results = ForwardReturnDatasetPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        uuid.UUID(catalog_artifact_id),
        uuid.UUID(universe_artifact_id),
        uuid.UUID(bundle_artifact_id),
        uuid.UUID(engine_artifact_id),
        requested_start=start,
        requested_end=end,
    )
    print(json.dumps([item.to_dict() for item in results], indent=2, ensure_ascii=False))
    return 0


def _publish_reserve(
    rate_dataset_artifact_id: str,
    calendar_artifact_id: str,
    model_artifact_id: str,
    version_number: int,
) -> int:
    result = ReservePublicationService(create_postgres_engine(get_settings().database_url)).publish(
        uuid.UUID(rate_dataset_artifact_id),
        uuid.UUID(calendar_artifact_id),
        uuid.UUID(model_artifact_id),
        version_number=version_number,
    )
    payload = asdict(result)
    payload["artifact_id"] = str(result.artifact_id)
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _publish_bundle(
    market_artifact_id: str,
    rate_artifact_id: str,
    reserve_artifact_id: str,
    calendar_artifact_id: str,
    version_number: int,
) -> int:
    engine = create_postgres_engine(get_settings().database_url)
    results = publish_data_bundle(
        engine,
        uuid.UUID(market_artifact_id),
        uuid.UUID(rate_artifact_id),
        uuid.UUID(reserve_artifact_id),
        uuid.UUID(calendar_artifact_id),
        version_number=version_number,
    )
    payload = []
    for result in results:
        item = asdict(result)
        item["artifact_id"] = str(result.artifact_id)
        payload.append(item)
        with engine.connect() as connection:
            coverage_end = connection.execute(
                text(
                    "SELECT coverage_end FROM data.data_bundle_version "
                    "WHERE artifact_id = :artifact_id"
                ),
                {"artifact_id": result.artifact_id},
            ).scalar_one()
        scheduled = MonitoringScheduler(engine).enqueue_for_data_bundle(
            data_bundle_artifact_id=result.artifact_id,
            as_of_session=coverage_end,
            known_at=datetime.now(UTC),
        )
        item["monitoring_work_item_ids"] = [str(value) for value in scheduled]
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _publish_eligibility(
    universe_artifact_id: str,
    requirement_artifact_id: str,
    bundle_artifact_id: str,
    start: date,
    end_inclusive: date,
    warmup_observations: int,
    version_number: int,
) -> int:
    result = EligibilityPublicationService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        uuid.UUID(universe_artifact_id),
        uuid.UUID(requirement_artifact_id),
        uuid.UUID(bundle_artifact_id),
        requested_start=start,
        requested_end=end_inclusive,
        warmup_observations=warmup_observations,
        version_number=version_number,
    )
    payload = asdict(result)
    payload["artifact_id"] = str(result.artifact_id)
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _artifact_list() -> int:
    print(json.dumps(_artifact_service().list_artifacts(), indent=2, ensure_ascii=False))
    return 0


def _artifact_show(artifact_id: str) -> int:
    payload = _artifact_service().describe(uuid.UUID(artifact_id))
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


def _artifact_invalidate(artifact_id: str, reason: str, replacement_artifact_id: str | None) -> int:
    _require_cli_operator()
    tainted = _artifact_service().invalidate(
        uuid.UUID(artifact_id),
        reason,
        uuid.UUID(replacement_artifact_id) if replacement_artifact_id else None,
    )
    print(
        json.dumps(
            {"invalidated_artifact_id": artifact_id, "tainted_dependents": list(map(str, tainted))},
            indent=2,
        )
    )
    return 0


def _run_api(host: str, port: int) -> int:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("The unauthenticated v0.2 API may only bind to a loopback address")
    import uvicorn

    uvicorn.run("style_rotation.api.app:app", host=host, port=port, reload=False)
    return 0


def _operations_collect_v022_probes(
    window_start_at: datetime,
    window_end_at: datetime,
    publish: bool,
) -> int:
    service = OperationsSLOProbeService(
        create_postgres_engine(get_settings().database_url)
    )
    if publish:
        publication = service.publish_window(
            window_start_at=window_start_at,
            window_end_at=window_end_at,
        )
        print(json.dumps(asdict(publication), indent=2, ensure_ascii=False, default=str))
        return 0
    observation = service.observe(
        window_start_at=window_start_at,
        window_end_at=window_end_at,
    )
    print(json.dumps(asdict(observation), indent=2, ensure_ascii=False, default=str))
    return 0


def _operations_publish_v022_readiness(
    slo_policy_version_id: str,
    window_start_at: datetime,
    window_end_at: datetime,
    measurement_ids: tuple[str, ...],
) -> int:
    if not measurement_ids:
        raise ValueError("Operations Readiness requires explicit Measurement IDs")
    result = OperationsReadinessService(
        create_postgres_engine(get_settings().database_url)
    ).publish(
        slo_policy_version_id=uuid.UUID(slo_policy_version_id),
        window_start_at=window_start_at,
        window_end_at=window_end_at,
        measurement_ids=tuple(uuid.UUID(value) for value in measurement_ids),
    )
    print(json.dumps(asdict(result), indent=2, ensure_ascii=False, default=str))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="style-rotation",
        description="Versioned US style rotation research platform",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    modules_parser = subparsers.add_parser("modules", help="Show v0.2 domain boundaries")
    modules_parser.add_argument("--json", action="store_true", dest="as_json")
    modules_parser.set_defaults(handler=lambda args: _show_modules(args.as_json))

    db_parser = subparsers.add_parser("db", help="Database migration, reset, and status")
    db_subparsers = db_parser.add_subparsers(dest="db_command", required=True)
    db_status_parser = db_subparsers.add_parser("status", help="Show migration and schema status")
    db_status_parser.add_argument("--json", action="store_true", dest="as_json")
    db_status_parser.set_defaults(handler=lambda args: _db_status(args.as_json))
    db_upgrade_parser = db_subparsers.add_parser("upgrade", help="Upgrade to the v0.2 head")
    db_upgrade_parser.set_defaults(handler=lambda _args: _db_upgrade())
    db_reset_parser = db_subparsers.add_parser("reset", help="Destructively rebuild a local DB")
    db_reset_parser.add_argument("--confirm-database", required=True)
    db_reset_parser.set_defaults(handler=lambda args: _db_reset(args.confirm_database))

    backup_parser = subparsers.add_parser("backup", help="Create and restore-test DB backups")
    backup_subparsers = backup_parser.add_subparsers(dest="backup_command", required=True)
    backup_create_parser = backup_subparsers.add_parser(
        "create", help="Create and checksum a PostgreSQL custom-format dump"
    )
    backup_create_parser.add_argument("--output", required=True)
    backup_create_parser.add_argument("--git-commit", required=True)
    backup_create_parser.add_argument("--docker-service")
    backup_create_parser.set_defaults(
        handler=lambda args: _backup_create(args.output, args.git_commit, args.docker_service)
    )
    backup_restore_parser = backup_subparsers.add_parser(
        "restore-test", help="Restore a backup into an isolated temporary database and verify it"
    )
    backup_restore_parser.add_argument("--backup-record-id", required=True)
    backup_restore_parser.add_argument("--docker-service", required=True)
    backup_restore_parser.set_defaults(
        handler=lambda args: _backup_restore_test(args.backup_record_id, args.docker_service)
    )
    object_create_parser = backup_subparsers.add_parser(
        "object-create",
        help="Create a portable strong-root Payload Object bundle for a DB backup",
    )
    object_create_parser.add_argument("--backup-record-id", required=True)
    object_create_parser.add_argument("--bundle-root", required=True)
    object_create_parser.add_argument("--object-root")
    object_create_parser.set_defaults(
        handler=lambda args: _backup_object_create(
            args.backup_record_id,
            args.bundle_root,
            args.object_root,
        )
    )
    object_restore_parser = backup_subparsers.add_parser(
        "object-restore",
        help="Restore a strong-root Payload Object bundle to an independent directory",
    )
    object_restore_parser.add_argument("--bundle-root", required=True)
    object_restore_parser.add_argument("--restored-object-root", required=True)
    object_restore_parser.add_argument("--object-root")
    object_restore_parser.set_defaults(
        handler=lambda args: _backup_object_restore(
            args.bundle_root,
            args.restored_object_root,
            args.object_root,
        )
    )
    joint_restore_parser = backup_subparsers.add_parser(
        "restore-joint",
        help="Restore DB and Object Store together, verify their closure, and publish evidence",
    )
    joint_restore_parser.add_argument("--backup-record-id", required=True)
    joint_restore_parser.add_argument("--docker-service", required=True)
    joint_restore_parser.add_argument("--bundle-root", required=True)
    joint_restore_parser.add_argument("--restored-object-root", required=True)
    joint_restore_parser.add_argument("--object-root")
    joint_restore_parser.set_defaults(
        handler=lambda args: _backup_restore_joint(
            args.backup_record_id,
            args.docker_service,
            args.bundle_root,
            args.restored_object_root,
            args.object_root,
        )
    )

    recovery_parser = subparsers.add_parser(
        "recovery", help="Publish operator-verified v0.22 recovery evidence"
    )
    recovery_subparsers = recovery_parser.add_subparsers(
        dest="recovery_command", required=True
    )
    restore_evidence_parser = recovery_subparsers.add_parser(
        "publish-restore-evidence",
        help="Read every restored strong-root Payload Object and publish restore evidence",
    )
    restore_evidence_parser.add_argument("--backup-record-id", required=True)
    restore_evidence_parser.add_argument("--restored-object-root", required=True)
    restore_evidence_parser.add_argument("--started-at", required=True, type=_parse_datetime)
    restore_evidence_parser.add_argument("--completed-at", required=True, type=_parse_datetime)
    restore_evidence_parser.set_defaults(
        handler=lambda args: _recovery_publish_restore_evidence(
            args.backup_record_id,
            args.restored_object_root,
            args.started_at,
            args.completed_at,
        )
    )
    rollback_evidence_parser = recovery_subparsers.add_parser(
        "publish-rollback-evidence",
        help="Run maintenance, historical-read and exact-replay probes and publish evidence",
    )
    rollback_evidence_parser.add_argument(
        "--rollback-transition-artifact-id", required=True
    )
    rollback_evidence_parser.add_argument("--v021-artifact-id", required=True)
    rollback_evidence_parser.add_argument("--replay-command-name", required=True)
    rollback_evidence_parser.add_argument("--replay-idempotency-key", required=True)
    rollback_evidence_parser.add_argument("--replay-request-file", required=True)
    rollback_evidence_parser.add_argument("--completed-at", required=True, type=_parse_datetime)
    rollback_evidence_parser.set_defaults(
        handler=lambda args: _recovery_publish_rollback_evidence(
            args.rollback_transition_artifact_id,
            args.v021_artifact_id,
            args.replay_command_name,
            args.replay_idempotency_key,
            args.replay_request_file,
            args.completed_at,
        )
    )
    release_preflight_parser = recovery_subparsers.add_parser(
        "release-preflight",
        help="Read-only validation of a proposed v0.22 release transition",
    )
    release_preflight_parser.add_argument(
        "--target",
        required=True,
        choices=("shadow", "explicit_eligible", "default", "maintenance_read_only"),
    )
    release_preflight_parser.add_argument(
        "--evidence",
        action="append",
        default=[],
        metavar="KEY=ARTIFACT_UUID",
    )
    release_preflight_parser.add_argument("--incident-file")
    release_preflight_parser.set_defaults(
        handler=lambda args: _recovery_release_preflight(
            args.target,
            tuple(args.evidence),
            args.incident_file,
        )
    )
    release_transition_parser = recovery_subparsers.add_parser(
        "release-transition",
        help="Preflight and explicitly publish one operator-authorized release transition",
    )
    release_transition_parser.add_argument(
        "--target",
        required=True,
        choices=("shadow", "explicit_eligible", "default", "maintenance_read_only"),
    )
    release_transition_parser.add_argument("--reason-code", required=True)
    release_transition_parser.add_argument("--reason", required=True)
    release_transition_parser.add_argument(
        "--evidence",
        action="append",
        default=[],
        metavar="KEY=ARTIFACT_UUID",
    )
    release_transition_parser.add_argument("--incident-file")
    release_transition_parser.set_defaults(
        handler=lambda args: _recovery_release_transition(
            args.target,
            args.reason_code,
            args.reason,
            tuple(args.evidence),
            args.incident_file,
        )
    )

    operations_parser = subparsers.add_parser(
        "operations", help="Observe and publish v0.22 operational evidence"
    )
    operations_subparsers = operations_parser.add_subparsers(
        dest="operations_command", required=True
    )
    operations_probe_parser = operations_subparsers.add_parser(
        "collect-v022-probes",
        help="Observe six frozen SLO domains, optionally publishing immutable Measurements",
    )
    operations_probe_parser.add_argument(
        "--window-start-at", required=True, type=_parse_datetime
    )
    operations_probe_parser.add_argument(
        "--window-end-at", required=True, type=_parse_datetime
    )
    operations_probe_parser.add_argument(
        "--publish", action="store_true", help="Publish observed nonempty domain Measurements"
    )
    operations_probe_parser.set_defaults(
        handler=lambda args: _operations_collect_v022_probes(
            args.window_start_at, args.window_end_at, args.publish
        )
    )
    operations_readiness_parser = operations_subparsers.add_parser(
        "publish-v022-readiness",
        help="Publish readiness from one explicit SLO Policy and exact-window Measurements",
    )
    operations_readiness_parser.add_argument(
        "--slo-policy-version-id", required=True
    )
    operations_readiness_parser.add_argument(
        "--window-start-at", required=True, type=_parse_datetime
    )
    operations_readiness_parser.add_argument(
        "--window-end-at", required=True, type=_parse_datetime
    )
    operations_readiness_parser.add_argument(
        "--measurement-id", action="append", required=True
    )
    operations_readiness_parser.set_defaults(
        handler=lambda args: _operations_publish_v022_readiness(
            args.slo_policy_version_id,
            args.window_start_at,
            args.window_end_at,
            tuple(args.measurement_id),
        )
    )

    storage_parser = subparsers.add_parser(
        "storage", help="Inspect Product-aware retention and cache lifecycle"
    )
    storage_subparsers = storage_parser.add_subparsers(
        dest="storage_command", required=True
    )
    storage_dry_run_parser = storage_subparsers.add_parser(
        "retention-dry-run",
        help="Classify retained Product evidence and reclaimable storage without mutating data",
    )
    storage_dry_run_parser.add_argument("--cache-ttl-days", type=int, default=14)
    storage_dry_run_parser.add_argument("--cache-quota-gib", type=int, default=10)
    storage_dry_run_parser.add_argument("--retain-suite-id", action="append", default=[])
    storage_dry_run_parser.set_defaults(
        handler=lambda args: _storage_retention_dry_run(
            args.cache_ttl_days,
            args.cache_quota_gib,
            tuple(args.retain_suite_id),
        )
    )

    idempotency_parser = subparsers.add_parser(
        "idempotency", help="Audit and explicitly repair interrupted command responses"
    )
    idempotency_subparsers = idempotency_parser.add_subparsers(
        dest="idempotency_command", required=True
    )
    idempotency_pending_parser = idempotency_subparsers.add_parser(
        "audit-pending", help="List commands whose outcome requires business-state audit"
    )
    idempotency_pending_parser.add_argument("--limit", type=int, default=100)
    idempotency_pending_parser.set_defaults(
        handler=lambda args: _idempotency_pending(args.limit)
    )
    idempotency_repair_parser = idempotency_subparsers.add_parser(
        "repair-response",
        help="Attach a reconstructed response without re-running the command",
    )
    idempotency_repair_parser.add_argument("--command-name", required=True)
    idempotency_repair_parser.add_argument("--idempotency-key", required=True)
    idempotency_repair_parser.add_argument(
        "--confirm-request-fingerprint", required=True, dest="request_fingerprint"
    )
    idempotency_repair_parser.add_argument("--response-file", required=True)
    idempotency_repair_parser.add_argument("--confirm-outcome-audited", required=True)
    idempotency_repair_parser.set_defaults(
        handler=lambda args: _idempotency_repair_response(
            args.command_name,
            args.idempotency_key,
            args.request_fingerprint,
            args.response_file,
            args.confirm_outcome_audited,
        )
    )

    bootstrap_parser = subparsers.add_parser("bootstrap", help="Publish research catalogs")
    bootstrap_subparsers = bootstrap_parser.add_subparsers(dest="bootstrap_command", required=True)
    catalogs_parser = bootstrap_subparsers.add_parser(
        "catalogs", help="Publish the M0 machine-readable catalogs"
    )
    catalogs_parser.add_argument("--catalog-dir", default="v0.2/catalogs")
    catalogs_parser.set_defaults(handler=lambda args: _bootstrap_catalogs(args.catalog_dir))
    scope_parser = bootstrap_subparsers.add_parser(
        "scope", help="Publish the M2A asset, universe, and data-requirement scope"
    )
    scope_parser.add_argument("--catalog-file", default="v0.2/catalogs/research_scope.v0.2.0.json")
    scope_parser.set_defaults(handler=lambda args: _bootstrap_scope(args.catalog_file))
    asset_registry_parser = bootstrap_subparsers.add_parser(
        "asset-registry", help="Publish the versioned v0.21 asset registry"
    )
    asset_registry_parser.add_argument(
        "--catalog-file", default="v0.21/catalogs/assets.v0.21.1.json"
    )
    asset_registry_parser.set_defaults(
        handler=lambda args: _bootstrap_asset_registry(args.catalog_file)
    )
    asset_identity_parser = bootstrap_subparsers.add_parser(
        "asset-identities", help="Bridge tradable v0.21 Securities to canonical Assets"
    )
    asset_identity_parser.add_argument(
        "--catalog-file", default="v0.21/catalogs/assets.v0.21.1.json"
    )
    asset_identity_parser.set_defaults(
        handler=lambda args: _bootstrap_asset_identities(args.catalog_file)
    )
    context_reference_asset_parser = bootstrap_subparsers.add_parser(
        "context-reference-assets",
        help="Publish non-tradable v0.23 Context reference asset identities",
    )
    context_reference_asset_parser.set_defaults(
        handler=lambda _args: _bootstrap_context_reference_assets()
    )
    v023_factor_library_parser = bootstrap_subparsers.add_parser(
        "factor-library-v023",
        help="Publish the v0.23 Factor Library and ordered Feature Packs",
    )
    v023_factor_library_parser.set_defaults(
        handler=lambda _args: _bootstrap_v023_factor_library()
    )
    v023_aggregation_parser = bootstrap_subparsers.add_parser(
        "aggregation-v2",
        help="Publish the v0.23 supervised raw-feature Aggregation v2 catalog",
    )
    v023_aggregation_parser.set_defaults(
        handler=lambda _args: _bootstrap_v023_aggregation_v2()
    )
    workspace_components_parser = bootstrap_subparsers.add_parser(
        "workspace-components", help="Publish v0.21 Factor, Signal, and Model options"
    )
    workspace_components_parser.add_argument(
        "--factor-file", default="v0.2/catalogs/factors.v0.2.0.json"
    )
    workspace_components_parser.add_argument(
        "--signal-file", default="v0.2/catalogs/signals.v0.2.0.json"
    )
    workspace_components_parser.add_argument(
        "--workspace-file", default="v0.21/catalogs/workspace_contracts.v0.21.0.json"
    )
    workspace_components_parser.set_defaults(
        handler=lambda args: _bootstrap_workspace_components(
            args.factor_file, args.signal_file, args.workspace_file
        )
    )
    data_contracts_parser = bootstrap_subparsers.add_parser(
        "data-contracts", help="Publish M2B source, series, and cleaning contracts"
    )
    data_contracts_parser.add_argument(
        "--catalog-file", default="v0.2/catalogs/data_contracts.v0.2.0.json"
    )
    data_contracts_parser.set_defaults(
        handler=lambda args: _bootstrap_data_contracts(args.catalog_file)
    )
    reserve_model_parser = bootstrap_subparsers.add_parser(
        "reserve-model", help="Publish the versioned DGS3MO cash-accrual model"
    )
    reserve_model_parser.set_defaults(handler=lambda _args: _bootstrap_reserve_model())

    data_parser = subparsers.add_parser("data", help="Acquire immutable source evidence")
    data_subparsers = data_parser.add_subparsers(dest="data_command", required=True)
    refresh_dry_run_parser = data_subparsers.add_parser(
        "refresh-dry-run",
        help="Plan one v0.23 incremental daily refresh without network or publication",
    )
    refresh_dry_run_parser.add_argument("--scope-file", required=True)
    refresh_dry_run_parser.add_argument(
        "--target-session", required=True, type=_parse_date
    )
    refresh_dry_run_parser.add_argument("--watermark", action="append", default=[])
    refresh_dry_run_parser.set_defaults(
        handler=lambda args: _data_refresh_dry_run(
            args.scope_file,
            args.target_session,
            tuple(args.watermark),
        )
    )
    refresh_status_parser = data_subparsers.add_parser(
        "refresh-status",
        help="Show v0.23 refresh runs, channel heads and the first root cause",
    )
    refresh_status_parser.set_defaults(handler=lambda _args: _data_refresh_status())
    fetch_parser = data_subparsers.add_parser(
        "fetch", help="Fetch and publish raw market/rate source snapshots"
    )
    fetch_parser.add_argument("--start", required=True, type=_parse_date)
    fetch_parser.add_argument("--end", required=True, type=_parse_date, dest="end_inclusive")
    fetch_parser.add_argument("--symbols", nargs="+", default=["IWF", "IWD", "IWO", "IWN", "SPY"])
    fetch_parser.add_argument("--skip-market", action="store_true")
    fetch_parser.add_argument("--skip-rate", action="store_true")
    fetch_parser.add_argument(
        "--rate-series",
        nargs="+",
        default=["DGS3MO"],
        help="FRED rate series to acquire (DGS3MO, DGS10, DGS2)",
    )
    fetch_parser.add_argument(
        "--market-series-key",
        choices=("us_etf_daily_market", "us_market_reference_daily"),
        default="us_etf_daily_market",
    )
    fetch_parser.set_defaults(
        handler=lambda args: _data_fetch(
            args.start,
            args.end_inclusive,
            tuple(args.symbols),
            args.skip_market,
            args.skip_rate,
            tuple(args.rate_series),
            args.market_series_key,
        )
    )
    calendar_parser = data_subparsers.add_parser(
        "calendar", help="Generate and publish a frozen XNYS calendar"
    )
    calendar_parser.add_argument("--start", required=True, type=_parse_date)
    calendar_parser.add_argument("--end", required=True, type=_parse_date, dest="end_inclusive")
    calendar_parser.add_argument("--version", type=int, default=1, dest="version_number")
    calendar_parser.set_defaults(
        handler=lambda args: _data_calendar(args.start, args.end_inclusive, args.version_number)
    )
    market_parser = data_subparsers.add_parser(
        "publish-market", help="Validate and publish a canonical daily-market dataset"
    )
    market_parser.add_argument("--snapshot-artifact-id", action="append", required=True)
    market_parser.add_argument("--calendar-artifact-id", required=True)
    market_parser.add_argument("--version", type=int, required=True, dest="version_number")
    market_parser.set_defaults(
        handler=lambda args: _canonical_market(
            tuple(args.snapshot_artifact_id),
            args.calendar_artifact_id,
            args.version_number,
        )
    )
    latest_market_parser = data_subparsers.add_parser(
        "publish-latest-market",
        help="Publish canonical bars from the latest snapshot of every requested symbol",
    )
    latest_market_parser.add_argument("--symbols", nargs="+", required=True)
    latest_market_parser.add_argument("--calendar-artifact-id", required=True)
    latest_market_parser.add_argument(
        "--version", type=int, required=True, dest="version_number"
    )
    latest_market_parser.set_defaults(
        handler=lambda args: _canonical_latest_market(
            tuple(args.symbols), args.calendar_artifact_id, args.version_number
        )
    )
    rate_parser = data_subparsers.add_parser(
        "publish-rate", help="Validate and publish a supported canonical FRED rate dataset"
    )
    rate_parser.add_argument("--snapshot-artifact-id", required=True)
    rate_parser.add_argument("--version", type=int, required=True, dest="version_number")
    rate_parser.set_defaults(
        handler=lambda args: _canonical_rate(args.snapshot_artifact_id, args.version_number)
    )
    reference_market_parser = data_subparsers.add_parser(
        "publish-reference-market",
        help="Validate and publish a canonical non-tradable market reference dataset",
    )
    reference_market_parser.add_argument("--snapshot-artifact-id", required=True)
    reference_market_parser.add_argument("--calendar-artifact-id", required=True)
    reference_market_parser.add_argument(
        "--version", type=int, required=True, dest="version_number"
    )
    reference_market_parser.set_defaults(
        handler=lambda args: _canonical_reference_market(
            args.snapshot_artifact_id,
            args.calendar_artifact_id,
            args.version_number,
        )
    )
    reserve_parser = data_subparsers.add_parser(
        "publish-reserve", help="Publish derived ACT/365 reserve-return intervals"
    )
    reserve_parser.add_argument("--rate-dataset-artifact-id", required=True)
    reserve_parser.add_argument("--calendar-artifact-id", required=True)
    reserve_parser.add_argument("--model-artifact-id", required=True)
    reserve_parser.add_argument("--version", type=int, required=True, dest="version_number")
    reserve_parser.set_defaults(
        handler=lambda args: _publish_reserve(
            args.rate_dataset_artifact_id,
            args.calendar_artifact_id,
            args.model_artifact_id,
            args.version_number,
        )
    )
    bundle_parser = data_subparsers.add_parser(
        "publish-bundle", help="Publish a fixed research data bundle"
    )
    bundle_parser.add_argument("--market-artifact-id", required=True)
    bundle_parser.add_argument("--rate-artifact-id", required=True)
    bundle_parser.add_argument("--reserve-artifact-id", required=True)
    bundle_parser.add_argument("--calendar-artifact-id", required=True)
    bundle_parser.add_argument("--version", type=int, required=True, dest="version_number")
    bundle_parser.set_defaults(
        handler=lambda args: _publish_bundle(
            args.market_artifact_id,
            args.rate_artifact_id,
            args.reserve_artifact_id,
            args.calendar_artifact_id,
            args.version_number,
        )
    )
    eligibility_parser = data_subparsers.add_parser(
        "publish-eligibility", help="Publish universe eligibility for one requested range"
    )
    eligibility_parser.add_argument("--universe-artifact-id", required=True)
    eligibility_parser.add_argument("--requirement-artifact-id", required=True)
    eligibility_parser.add_argument("--bundle-artifact-id", required=True)
    eligibility_parser.add_argument("--start", required=True, type=_parse_date)
    eligibility_parser.add_argument("--end", required=True, type=_parse_date, dest="end_inclusive")
    eligibility_parser.add_argument("--warmup-observations", type=int, default=253)
    eligibility_parser.add_argument("--version", type=int, required=True, dest="version_number")
    eligibility_parser.set_defaults(
        handler=lambda args: _publish_eligibility(
            args.universe_artifact_id,
            args.requirement_artifact_id,
            args.bundle_artifact_id,
            args.start,
            args.end_inclusive,
            args.warmup_observations,
            args.version_number,
        )
    )
    target_parser = data_subparsers.add_parser(
        "bootstrap-forward-returns", help="Materialize versioned forward-return targets"
    )
    target_parser.add_argument(
        "--catalog-file", default="v0.2/catalogs/forward_returns.v0.2.0.json"
    )
    target_parser.set_defaults(handler=lambda args: _forward_return_bootstrap(args.catalog_file))
    target_engine_parser = data_subparsers.add_parser(
        "bootstrap-forward-return-engine",
        help="Publish the deterministic forward-return engine version",
    )
    target_engine_parser.add_argument("--git-commit", required=True)
    target_engine_parser.add_argument("--dependency-lock-file", default="requirements.lock")
    target_engine_parser.add_argument("--version", type=int, default=1)
    target_engine_parser.set_defaults(
        handler=lambda args: _forward_return_bootstrap_engine(
            args.git_commit, args.dependency_lock_file, args.version
        )
    )
    target_publish_parser = data_subparsers.add_parser(
        "publish-forward-returns", help="Calculate immutable forward-return datasets"
    )
    target_publish_parser.add_argument("--catalog-artifact-id", required=True)
    target_publish_parser.add_argument("--universe-artifact-id", required=True)
    target_publish_parser.add_argument("--bundle-artifact-id", required=True)
    target_publish_parser.add_argument("--engine-artifact-id", required=True)
    target_publish_parser.add_argument("--start", required=True, type=_parse_date)
    target_publish_parser.add_argument("--end", required=True, type=_parse_date)
    target_publish_parser.set_defaults(
        handler=lambda args: _forward_return_publish(
            args.catalog_artifact_id,
            args.universe_artifact_id,
            args.bundle_artifact_id,
            args.engine_artifact_id,
            args.start,
            args.end,
        )
    )

    artifact_parser = subparsers.add_parser("artifact", help="Inspect artifact identity/status")
    artifact_subparsers = artifact_parser.add_subparsers(dest="artifact_command", required=True)
    artifact_list_parser = artifact_subparsers.add_parser("list", help="List artifacts")
    artifact_list_parser.set_defaults(handler=lambda _args: _artifact_list())
    artifact_show_parser = artifact_subparsers.add_parser("show", help="Show one artifact")
    artifact_show_parser.add_argument("artifact_id")
    artifact_show_parser.set_defaults(handler=lambda args: _artifact_show(args.artifact_id))
    invalidate_parser = artifact_subparsers.add_parser(
        "invalidate", help="Invalidate one artifact and taint downstream dependents"
    )
    invalidate_parser.add_argument("artifact_id")
    invalidate_parser.add_argument("--reason", required=True)
    invalidate_parser.add_argument("--replacement-artifact-id")
    invalidate_parser.set_defaults(
        handler=lambda args: _artifact_invalidate(
            args.artifact_id, args.reason, args.replacement_artifact_id
        )
    )

    lineage_parser = subparsers.add_parser("lineage", help="Inspect immutable lineage manifests")
    lineage_subparsers = lineage_parser.add_subparsers(dest="lineage_command", required=True)
    lineage_show_parser = lineage_subparsers.add_parser("show", help="Show expanded lineage")
    lineage_show_parser.add_argument("artifact_id")
    lineage_show_parser.set_defaults(handler=lambda args: _artifact_show(args.artifact_id))

    api_parser = subparsers.add_parser("api", help="Run the local read-only API and application")
    api_parser.add_argument("--host", default=get_settings().api_host)
    api_parser.add_argument("--port", type=int, default=get_settings().api_port)
    api_parser.set_defaults(handler=lambda args: _run_api(args.host, args.port))

    factor_parser = subparsers.add_parser(
        "factor", help="Materialize factor definitions and publish factor datasets"
    )
    factor_subparsers = factor_parser.add_subparsers(dest="factor_command", required=True)
    factor_bootstrap_parser = factor_subparsers.add_parser(
        "bootstrap", help="Materialize the published M0 factor catalog"
    )
    factor_bootstrap_parser.add_argument(
        "--catalog-file", default="v0.2/catalogs/factors.v0.2.0.json"
    )
    factor_bootstrap_parser.set_defaults(handler=lambda args: _factor_bootstrap(args.catalog_file))
    factor_materialization_parser = factor_subparsers.add_parser(
        "publish-materialization-v023",
        help="Register a verified v0.23 factor materialization manifest in lineage",
    )
    factor_materialization_parser.add_argument("--manifest-file", required=True)
    factor_materialization_parser.set_defaults(
        handler=lambda args: _publish_v023_factor_materialization(args.manifest_file)
    )
    diagnostic_worker_parser = factor_subparsers.add_parser(
        "run-processing-diagnostics-v023",
        help="Consume queued v0.23 processing-node diagnostic sidecars",
    )
    diagnostic_worker_parser.add_argument(
        "--worker-key",
        default="v023-processing-diagnostic-local",
    )
    diagnostic_worker_parser.add_argument("--max-items", type=int, default=1)
    diagnostic_worker_parser.set_defaults(
        handler=lambda args: _run_v023_processing_diagnostics(
            args.worker_key,
            args.max_items,
        )
    )
    factor_selection_parser = factor_subparsers.add_parser(
        "publish-selection-v023",
        help="Publish an explicit ordered v0.23 research graph feature selection",
    )
    factor_selection_parser.add_argument(
        "--asset-type",
        required=True,
        choices=("stock", "adr", "etf", "etp"),
    )
    factor_selection_parser.add_argument("--pack-key", action="append", default=[])
    factor_selection_parser.add_argument(
        "--definition-id",
        action="append",
        default=[],
    )
    factor_selection_parser.add_argument("--broadcast-context", action="store_true")
    factor_selection_parser.add_argument(
        "--materialization-artifact-id",
        action="append",
        default=[],
    )
    factor_selection_parser.set_defaults(
        handler=lambda args: _publish_v023_feature_selection(
            args.asset_type,
            tuple(args.pack_key),
            tuple(args.definition_id),
            args.broadcast_context,
            tuple(args.materialization_artifact_id),
        )
    )
    signal_view_parser = factor_subparsers.add_parser(
        "publish-signal-view-v023",
        help="Publish a deterministic v0.23 Signal View bound to one Feature Selection",
    )
    signal_view_parser.add_argument(
        "--asset-type",
        required=True,
        choices=("stock", "adr", "etf", "etp"),
    )
    signal_view_parser.add_argument("--asset-context-fingerprint", required=True)
    signal_view_parser.add_argument("--definition-id", required=True)
    signal_view_parser.add_argument("--transform-json", action="append", required=True)
    signal_view_parser.add_argument("--broadcast-context", action="store_true")
    signal_view_parser.add_argument(
        "--selection-pack-key",
        action="append",
        default=[],
    )
    signal_view_parser.add_argument(
        "--selection-definition-id",
        action="append",
        default=[],
    )
    signal_view_parser.add_argument(
        "--selection-broadcast-context",
        action="store_true",
    )
    signal_view_parser.set_defaults(
        handler=lambda args: _publish_v023_signal_view(
            args.asset_type,
            args.asset_context_fingerprint,
            args.definition_id,
            tuple(args.transform_json),
            args.broadcast_context,
            tuple(args.selection_pack_key),
            tuple(args.selection_definition_id),
            args.selection_broadcast_context,
        )
    )
    aggregation_v2_parser = factor_subparsers.add_parser(
        "publish-aggregation-v2",
        help="Publish a compiled v0.23 supervised Aggregation v2 specification",
    )
    aggregation_v2_parser.add_argument(
        "--asset-type",
        required=True,
        choices=("stock", "adr", "etf", "etp"),
    )
    aggregation_v2_parser.add_argument(
        "--family-key",
        required=True,
        choices=(
            "ols_cross_sectional_regression",
            "ridge_cross_sectional_regression",
            "random_forest_cross_sectional_regression",
            "lightgbm_cross_sectional_regression",
            "xgboost_cross_sectional_regression",
        ),
    )
    aggregation_v2_parser.add_argument(
        "--target-key",
        required=True,
        choices=("forward_rank_h5", "forward_rank_h10", "forward_rank_h21"),
    )
    aggregation_v2_parser.add_argument("--training-preset-key", required=True)
    aggregation_v2_parser.add_argument(
        "--selection-pack-key",
        action="append",
        default=[],
    )
    aggregation_v2_parser.add_argument(
        "--selection-definition-id",
        action="append",
        default=[],
    )
    aggregation_v2_parser.add_argument(
        "--selection-broadcast-context",
        action="store_true",
    )
    aggregation_v2_parser.set_defaults(
        handler=lambda args: _publish_v023_aggregation_v2(
            args.asset_type,
            args.family_key,
            args.target_key,
            args.training_preset_key,
            tuple(args.selection_pack_key),
            tuple(args.selection_definition_id),
            args.selection_broadcast_context,
        )
    )
    factor_engine_parser = factor_subparsers.add_parser(
        "bootstrap-engine", help="Publish the deterministic factor engine version"
    )
    factor_engine_parser.add_argument("--git-commit", required=True)
    factor_engine_parser.add_argument("--dependency-lock-file", default="requirements.lock")
    factor_engine_parser.add_argument("--version", type=int, default=1)
    factor_engine_parser.set_defaults(
        handler=lambda args: _factor_bootstrap_engine(
            args.git_commit, args.dependency_lock_file, args.version
        )
    )
    factor_publish_parser = factor_subparsers.add_parser(
        "publish", help="Calculate and publish all variants in a factor catalog"
    )
    factor_publish_parser.add_argument("--factor-catalog-artifact-id", required=True)
    factor_publish_parser.add_argument("--bundle-artifact-id", required=True)
    factor_publish_parser.add_argument("--eligibility-artifact-id", required=True)
    factor_publish_parser.add_argument("--engine-artifact-id", required=True)
    factor_publish_parser.set_defaults(
        handler=lambda args: _factor_publish(
            args.factor_catalog_artifact_id,
            args.bundle_artifact_id,
            args.eligibility_artifact_id,
            args.engine_artifact_id,
        )
    )
    factor_diagnostic_engine_parser = factor_subparsers.add_parser(
        "bootstrap-diagnostic-engine", help="Publish the factor diagnostic engine version"
    )
    factor_diagnostic_engine_parser.add_argument("--git-commit", required=True)
    factor_diagnostic_engine_parser.add_argument(
        "--dependency-lock-file", default="requirements.lock"
    )
    factor_diagnostic_engine_parser.add_argument("--version", type=int, default=1)
    factor_diagnostic_engine_parser.set_defaults(
        handler=lambda args: _factor_bootstrap_diagnostic_engine(
            args.git_commit, args.dependency_lock_file, args.version
        )
    )
    factor_diagnose_parser = factor_subparsers.add_parser(
        "diagnose", help="Publish factor-layer distribution and correlation diagnostics"
    )
    factor_diagnose_parser.add_argument("--factor-catalog-artifact-id", required=True)
    factor_diagnose_parser.add_argument("--bundle-artifact-id", required=True)
    factor_diagnose_parser.add_argument("--eligibility-artifact-id", required=True)
    factor_diagnose_parser.add_argument("--factor-engine-artifact-id", required=True)
    factor_diagnose_parser.add_argument("--diagnostic-engine-artifact-id", required=True)
    factor_diagnose_parser.set_defaults(
        handler=lambda args: _factor_diagnose(
            args.factor_catalog_artifact_id,
            args.bundle_artifact_id,
            args.eligibility_artifact_id,
            args.factor_engine_artifact_id,
            args.diagnostic_engine_artifact_id,
        )
    )

    signal_parser = subparsers.add_parser(
        "signal", help="Materialize versioned signal definitions and transformations"
    )
    signal_subparsers = signal_parser.add_subparsers(dest="signal_command", required=True)
    signal_bootstrap_parser = signal_subparsers.add_parser(
        "bootstrap", help="Materialize the published M0 signal catalog"
    )
    signal_bootstrap_parser.add_argument(
        "--catalog-file", default="v0.2/catalogs/signals.v0.2.0.json"
    )
    signal_bootstrap_parser.set_defaults(handler=lambda args: _signal_bootstrap(args.catalog_file))
    signal_engine_parser = signal_subparsers.add_parser(
        "bootstrap-engine", help="Publish the deterministic signal engine version"
    )
    signal_engine_parser.add_argument("--git-commit", required=True)
    signal_engine_parser.add_argument("--dependency-lock-file", default="requirements.lock")
    signal_engine_parser.add_argument("--version", type=int, default=1)
    signal_engine_parser.set_defaults(
        handler=lambda args: _signal_bootstrap_engine(
            args.git_commit, args.dependency_lock_file, args.version
        )
    )
    signal_publish_parser = signal_subparsers.add_parser(
        "publish", help="Calculate and publish all versions in a signal catalog"
    )
    signal_publish_parser.add_argument("--signal-catalog-artifact-id", required=True)
    signal_publish_parser.add_argument("--factor-catalog-artifact-id", required=True)
    signal_publish_parser.add_argument("--bundle-artifact-id", required=True)
    signal_publish_parser.add_argument("--eligibility-artifact-id", required=True)
    signal_publish_parser.add_argument("--factor-engine-artifact-id", required=True)
    signal_publish_parser.add_argument("--signal-engine-artifact-id", required=True)
    signal_publish_parser.set_defaults(
        handler=lambda args: _signal_publish(
            args.signal_catalog_artifact_id,
            args.factor_catalog_artifact_id,
            args.bundle_artifact_id,
            args.eligibility_artifact_id,
            args.factor_engine_artifact_id,
            args.signal_engine_artifact_id,
        )
    )
    signal_evaluation_engine_parser = signal_subparsers.add_parser(
        "bootstrap-evaluation-engine",
        help="Publish the deterministic Signal evaluation engine version",
    )
    signal_evaluation_engine_parser.add_argument("--git-commit", required=True)
    signal_evaluation_engine_parser.add_argument(
        "--dependency-lock-file", default="requirements.lock"
    )
    signal_evaluation_engine_parser.add_argument("--version", type=int, default=1)
    signal_evaluation_engine_parser.set_defaults(
        handler=lambda args: _signal_bootstrap_evaluation_engine(
            args.git_commit, args.dependency_lock_file, args.version
        )
    )
    signal_evaluate_parser = signal_subparsers.add_parser(
        "evaluate", help="Publish Signal IC, spread, stability, event, and redundancy diagnostics"
    )
    signal_evaluate_parser.add_argument("--signal-catalog-artifact-id", required=True)
    signal_evaluate_parser.add_argument("--forward-return-artifact-id", required=True)
    signal_evaluate_parser.add_argument("--signal-engine-artifact-id", required=True)
    signal_evaluate_parser.add_argument("--evaluation-engine-artifact-id", required=True)
    signal_evaluate_parser.set_defaults(
        handler=lambda args: _signal_evaluate(
            args.signal_catalog_artifact_id,
            args.forward_return_artifact_id,
            args.signal_engine_artifact_id,
            args.evaluation_engine_artifact_id,
        )
    )

    model_parser = subparsers.add_parser(
        "model", help="Materialize immutable model methods and specifications"
    )
    model_subparsers = model_parser.add_subparsers(dest="model_command", required=True)
    model_bootstrap_parser = model_subparsers.add_parser(
        "bootstrap", help="Materialize the published M0 model catalog"
    )
    model_bootstrap_parser.add_argument(
        "--catalog-file", default="v0.2/catalogs/models.v0.2.0.json"
    )
    model_bootstrap_parser.set_defaults(handler=lambda args: _model_bootstrap(args.catalog_file))
    model_engine_parser = model_subparsers.add_parser(
        "bootstrap-engine", help="Publish the deterministic Model engine version"
    )
    model_engine_parser.add_argument("--git-commit", required=True)
    model_engine_parser.add_argument("--dependency-lock-file", default="requirements.lock")
    model_engine_parser.add_argument("--version", type=int, default=1)
    model_engine_parser.set_defaults(
        handler=lambda args: _model_bootstrap_engine(
            args.git_commit, args.dependency_lock_file, args.version
        )
    )
    model_publish_parser = model_subparsers.add_parser(
        "publish", help="Calculate and publish every specification in a Model catalog"
    )
    model_publish_parser.add_argument("--model-catalog-artifact-id", required=True)
    model_publish_parser.add_argument("--signal-catalog-artifact-id", required=True)
    model_publish_parser.add_argument("--bundle-artifact-id", required=True)
    model_publish_parser.add_argument("--eligibility-artifact-id", required=True)
    model_publish_parser.add_argument("--signal-engine-artifact-id", required=True)
    model_publish_parser.add_argument("--model-engine-artifact-id", required=True)
    model_publish_parser.set_defaults(
        handler=lambda args: _model_publish(
            args.model_catalog_artifact_id,
            args.signal_catalog_artifact_id,
            args.bundle_artifact_id,
            args.eligibility_artifact_id,
            args.signal_engine_artifact_id,
            args.model_engine_artifact_id,
        )
    )
    model_evaluation_engine_parser = model_subparsers.add_parser(
        "bootstrap-evaluation-engine",
        help="Publish the deterministic Model evaluation engine version",
    )
    model_evaluation_engine_parser.add_argument("--git-commit", required=True)
    model_evaluation_engine_parser.add_argument(
        "--dependency-lock-file", default="requirements.lock"
    )
    model_evaluation_engine_parser.add_argument("--version", type=int, default=1)
    model_evaluation_engine_parser.set_defaults(
        handler=lambda args: _model_bootstrap_evaluation_engine(
            args.git_commit, args.dependency_lock_file, args.version
        )
    )
    model_evaluate_parser = model_subparsers.add_parser(
        "evaluate",
        help="Publish Model IC, stability, redundancy, dispersion, and ablation diagnostics",
    )
    model_evaluate_parser.add_argument("--model-catalog-artifact-id", required=True)
    model_evaluate_parser.add_argument("--forward-return-artifact-id", required=True)
    model_evaluate_parser.add_argument("--model-engine-artifact-id", required=True)
    model_evaluate_parser.add_argument("--evaluation-engine-artifact-id", required=True)
    model_evaluate_parser.set_defaults(
        handler=lambda args: _model_evaluate(
            args.model_catalog_artifact_id,
            args.forward_return_artifact_id,
            args.model_engine_artifact_id,
            args.evaluation_engine_artifact_id,
        )
    )

    strategy_parser = subparsers.add_parser(
        "strategy", help="Materialize immutable strategy contracts and variants"
    )
    strategy_subparsers = strategy_parser.add_subparsers(dest="strategy_command", required=True)
    strategy_bootstrap_parser = strategy_subparsers.add_parser(
        "bootstrap", help="Materialize the published M0 strategy catalog"
    )
    strategy_bootstrap_parser.add_argument(
        "--catalog-file", default="v0.2/catalogs/strategies.v0.2.0.json"
    )
    strategy_bootstrap_parser.set_defaults(
        handler=lambda args: _strategy_bootstrap(args.catalog_file)
    )
    strategy_product_parser = strategy_subparsers.add_parser(
        "publish-product", help="Publish one complete immutable Strategy Product identity"
    )
    strategy_product_parser.add_argument("--strategy-catalog-artifact-id", required=True)
    strategy_product_parser.add_argument("--model-catalog-artifact-id", required=True)
    strategy_product_parser.add_argument("--universe-artifact-id", required=True)
    strategy_product_parser.add_argument("--model-specification-key", required=True)
    strategy_product_parser.add_argument("--strategy-variant-key", required=True)
    strategy_product_parser.add_argument("--schedule-key", required=True)
    strategy_product_parser.set_defaults(
        handler=lambda args: _strategy_publish_product(
            args.strategy_catalog_artifact_id,
            args.model_catalog_artifact_id,
            args.universe_artifact_id,
            args.model_specification_key,
            args.strategy_variant_key,
            args.schedule_key,
        )
    )
    strategy_engine_parser = strategy_subparsers.add_parser(
        "bootstrap-target-engine", help="Publish the deterministic Strategy Target engine"
    )
    strategy_engine_parser.add_argument("--git-commit", required=True)
    strategy_engine_parser.add_argument("--dependency-lock-file", default="requirements.lock")
    strategy_engine_parser.add_argument("--version", type=int, default=1)
    strategy_engine_parser.set_defaults(
        handler=lambda args: _strategy_bootstrap_target_engine(
            args.git_commit, args.dependency_lock_file, args.version
        )
    )
    strategy_target_parser = strategy_subparsers.add_parser(
        "publish-target", help="Calculate and publish one immutable Strategy Target Path"
    )
    strategy_target_parser.add_argument("--product-artifact-id", required=True)
    strategy_target_parser.add_argument("--model-dataset-artifact-id", required=True)
    strategy_target_parser.add_argument("--target-engine-artifact-id", required=True)
    strategy_target_parser.add_argument("--auxiliary-signal-dataset-artifact-id")
    strategy_target_parser.set_defaults(
        handler=lambda args: _strategy_publish_target(
            args.product_artifact_id,
            args.model_dataset_artifact_id,
            args.target_engine_artifact_id,
            args.auxiliary_signal_dataset_artifact_id,
        )
    )
    strategy_grid_parser = strategy_subparsers.add_parser(
        "publish-grid",
        help="Publish a recoverable Model × Strategy × K × frequency target matrix",
    )
    strategy_grid_parser.add_argument("--strategy-catalog-artifact-id", required=True)
    strategy_grid_parser.add_argument("--model-catalog-artifact-id", required=True)
    strategy_grid_parser.add_argument("--universe-artifact-id", required=True)
    strategy_grid_parser.add_argument("--data-bundle-artifact-id", required=True)
    strategy_grid_parser.add_argument("--eligibility-artifact-id", required=True)
    strategy_grid_parser.add_argument("--target-engine-artifact-id", required=True)
    strategy_grid_parser.add_argument("--auxiliary-signal-dataset-artifact-id", required=True)
    strategy_grid_parser.add_argument("--model-specification-key", action="append")
    strategy_grid_parser.add_argument(
        "--k", action="append", type=int, choices=(1, 2, 3), default=None
    )
    strategy_grid_parser.add_argument(
        "--frequency", action="append", choices=("weekly", "monthly"), default=None
    )
    strategy_grid_parser.add_argument("--required-history-start", type=_parse_date)
    strategy_grid_parser.add_argument("--required-history-end", type=_parse_date)
    strategy_grid_parser.set_defaults(
        handler=lambda args: _strategy_publish_grid(
            args.strategy_catalog_artifact_id,
            args.model_catalog_artifact_id,
            args.universe_artifact_id,
            args.data_bundle_artifact_id,
            args.eligibility_artifact_id,
            args.target_engine_artifact_id,
            args.auxiliary_signal_dataset_artifact_id,
            tuple(args.model_specification_key) if args.model_specification_key else None,
            tuple(args.k) if args.k else (2,),
            tuple(args.frequency) if args.frequency else ("weekly", "monthly"),
            args.required_history_start,
            args.required_history_end,
        )
    )

    experiment_parser = subparsers.add_parser(
        "experiment", help="Publish versioned portfolio accounting paths"
    )
    experiment_subparsers = experiment_parser.add_subparsers(
        dest="experiment_command", required=True
    )
    v021_worker_parser = experiment_subparsers.add_parser(
        "run-v021-worker",
        help="Claim and execute v0.21 Predictive/Portfolio Cells from the persistent queue",
    )
    v021_worker_parser.add_argument("--worker-id", default="v021-local-worker")
    v021_worker_parser.add_argument("--max-items", type=int, default=1)
    v021_worker_parser.add_argument(
        "--forever", action="store_true", help="Poll continuously and recover queued work"
    )
    v021_worker_parser.add_argument("--poll-seconds", type=float, default=1.0)
    v021_worker_parser.set_defaults(
        handler=lambda args: _experiment_run_v021_worker(
            args.worker_id, args.max_items, args.forever, args.poll_seconds
        )
    )
    v021_monitor_parser = experiment_subparsers.add_parser(
        "run-v021-monitoring-worker",
        help="Execute post-activation Product monitoring jobs over newer Data Bundles",
    )
    v021_monitor_parser.add_argument("--worker-id", default="v021-monitoring-worker")
    v021_monitor_parser.add_argument("--max-items", type=int, default=1)
    v021_monitor_parser.add_argument(
        "--forever", action="store_true", help="Poll continuously and recover monitoring work"
    )
    v021_monitor_parser.add_argument("--poll-seconds", type=float, default=1.0)
    v021_monitor_parser.set_defaults(
        handler=lambda args: _product_run_v021_monitoring_worker(
            args.worker_id, args.max_items, args.forever, args.poll_seconds
        )
    )
    v021_export_parser = experiment_subparsers.add_parser(
        "run-signal-export-worker",
        help="Build queued Signal research exports outside the API process",
    )
    v021_export_parser.add_argument("--worker-id", default="signal-export-worker")
    v021_export_parser.add_argument("--max-items", type=int, default=1)
    v021_export_parser.add_argument(
        "--forever", action="store_true", help="Poll continuously and recover export work"
    )
    v021_export_parser.add_argument("--poll-seconds", type=float, default=1.0)
    v021_export_parser.set_defaults(
        handler=lambda args: _signal_run_research_export_worker(
            args.worker_id, args.max_items, args.forever, args.poll_seconds
        )
    )
    v022_shadow_parser = experiment_subparsers.add_parser(
        "run-v022-shadow-worker",
        help="Advance exact v0.21/v0.22 Shadow Product decisions and comparisons",
    )
    _configure_v022_shadow_worker(v022_shadow_parser)
    v022_shadow_parser.set_defaults(handler=_run_v022_shadow_worker)
    v021_schedule_parser = experiment_subparsers.add_parser(
        "schedule-v021-monitoring",
        help="Schedule every active Product candidate for one newly published Data Bundle",
    )
    v021_schedule_parser.add_argument("--data-bundle-artifact-id", required=True)
    v021_schedule_parser.add_argument("--as-of-session", required=True, type=_parse_date)
    v021_schedule_parser.add_argument("--known-at", required=True, type=_parse_datetime)
    v021_schedule_parser.set_defaults(
        handler=lambda args: _product_schedule_v021_monitoring(
            args.data_bundle_artifact_id, args.as_of_session, args.known_at
        )
    )
    v021_gate_parser = experiment_subparsers.add_parser(
        "calibrate-v021-release-gates",
        help="Publish PIT, terminal-event and impact evidence for a Comparison Context",
    )
    v021_gate_parser.add_argument("--comparison-context-artifact-id", required=True)
    v021_gate_parser.add_argument("--version", type=int, default=1)
    v021_gate_parser.add_argument("--impact-coefficient", type=Decimal, default=Decimal("0.5"))
    v021_gate_parser.add_argument("--impact-maximum-bps", type=Decimal, default=Decimal("50"))
    v021_gate_parser.add_argument(
        "--defensive-basket-version",
        choices=(
            "standard_defensive_basket_long_history_v1",
            "standard_defensive_basket_tradable_v1",
        ),
        default="standard_defensive_basket_long_history_v1",
    )
    v021_gate_parser.set_defaults(
        handler=lambda args: _workspace_calibrate_v021_gates(
            args.comparison_context_artifact_id,
            args.version,
            args.impact_coefficient,
            args.impact_maximum_bps,
            args.defensive_basket_version,
        )
    )
    accounting_engine_parser = experiment_subparsers.add_parser(
        "bootstrap-accounting-engine",
        help="Publish the deterministic gross Portfolio Accounting engine",
    )
    accounting_engine_parser.add_argument("--git-commit", required=True)
    accounting_engine_parser.add_argument("--dependency-lock-file", default="requirements.lock")
    accounting_engine_parser.add_argument("--version", type=int, default=1)
    accounting_engine_parser.set_defaults(
        handler=lambda args: _experiment_bootstrap_accounting_engine(
            args.git_commit, args.dependency_lock_file, args.version
        )
    )
    gross_parser = experiment_subparsers.add_parser(
        "publish-gross", help="Calculate and publish one immutable Gross Portfolio Path"
    )
    gross_parser.add_argument("--target-path-artifact-id", required=True)
    gross_parser.add_argument("--accounting-engine-artifact-id", required=True)
    gross_parser.set_defaults(
        handler=lambda args: _experiment_publish_gross(
            args.target_path_artifact_id, args.accounting_engine_artifact_id
        )
    )
    cost_model_parser = experiment_subparsers.add_parser(
        "bootstrap-cost-model",
        help="Publish the formal linear cost model and 2/5/10 bps scenarios",
    )
    cost_model_parser.add_argument("--version", type=int, default=1)
    cost_model_parser.set_defaults(
        handler=lambda args: _experiment_bootstrap_cost_model(args.version)
    )
    net_parser = experiment_subparsers.add_parser(
        "publish-net", help="Calculate and publish one immutable Net Cost Path"
    )
    net_parser.add_argument("--gross-path-artifact-id", required=True)
    net_parser.add_argument("--cost-scenario-artifact-id", required=True)
    net_parser.set_defaults(
        handler=lambda args: _experiment_publish_net(
            args.gross_path_artifact_id, args.cost_scenario_artifact_id
        )
    )
    benchmark_catalog_parser = experiment_subparsers.add_parser(
        "bootstrap-benchmarks",
        help="Publish product and research Benchmark definitions and versions",
    )
    benchmark_catalog_parser.add_argument("--version", type=int, default=1)
    benchmark_catalog_parser.set_defaults(
        handler=lambda args: _experiment_bootstrap_benchmarks(args.version)
    )
    benchmark_engine_parser = experiment_subparsers.add_parser(
        "bootstrap-benchmark-engine",
        help="Publish the deterministic Benchmark Target engine",
    )
    benchmark_engine_parser.add_argument("--git-commit", required=True)
    benchmark_engine_parser.add_argument("--dependency-lock-file", default="requirements.lock")
    benchmark_engine_parser.add_argument("--version", type=int, default=1)
    benchmark_engine_parser.set_defaults(
        handler=lambda args: _experiment_bootstrap_benchmark_engine(
            args.git_commit, args.dependency_lock_file, args.version
        )
    )
    benchmark_target_parser = experiment_subparsers.add_parser(
        "publish-benchmark-target",
        help="Publish one Benchmark Target Path aligned to a reference Strategy Target",
    )
    benchmark_target_parser.add_argument("--reference-target-artifact-id", required=True)
    benchmark_target_parser.add_argument("--benchmark-version-artifact-id", required=True)
    benchmark_target_parser.add_argument("--benchmark-engine-artifact-id", required=True)
    benchmark_target_parser.set_defaults(
        handler=lambda args: _experiment_publish_benchmark_target(
            args.reference_target_artifact_id,
            args.benchmark_version_artifact_id,
            args.benchmark_engine_artifact_id,
        )
    )
    release_cell_parser = experiment_subparsers.add_parser(
        "run-release-cell",
        help="Bootstrap all experiment dependencies and execute one accepted release result",
    )
    release_cell_parser.add_argument("--target-path-artifact-id", required=True)
    release_cell_parser.add_argument("--git-commit", required=True)
    release_cell_parser.add_argument("--dependency-lock-file", default="requirements.lock")
    release_cell_parser.add_argument("--as-of", required=True, type=_parse_date)
    release_cell_parser.add_argument(
        "--interval",
        choices=FORMAL_INTERVALS,
        default="full_history",
    )
    release_cell_parser.add_argument("--cost-bps", choices=(2, 5, 10), type=int, default=5)
    release_cell_parser.add_argument("--suite-key", default="v02_release")
    release_cell_parser.add_argument("--version", type=int, default=1)
    release_cell_parser.add_argument("--required-warmup-observations", type=int, default=253)
    release_cell_parser.set_defaults(
        handler=lambda args: _experiment_run_release_cell(
            args.target_path_artifact_id,
            args.git_commit,
            args.dependency_lock_file,
            args.as_of,
            args.interval,
            args.cost_bps,
            args.suite_key,
            args.version,
            args.required_warmup_observations,
        )
    )
    release_suite_parser = experiment_subparsers.add_parser(
        "run-release-suite",
        help="Execute published Strategy Targets across the formal cost and interval matrix",
    )
    release_target_group = release_suite_parser.add_mutually_exclusive_group(required=True)
    release_target_group.add_argument("--target-path-artifact-id", action="append")
    release_target_group.add_argument("--target-engine-artifact-id")
    release_suite_parser.add_argument("--expected-target-count", type=int)
    release_suite_parser.add_argument("--git-commit", required=True)
    release_suite_parser.add_argument("--dependency-lock-file", default="requirements.lock")
    release_suite_parser.add_argument("--as-of", required=True, type=_parse_date)
    release_suite_parser.add_argument("--interval", action="append", choices=FORMAL_INTERVALS)
    release_suite_parser.add_argument(
        "--cost-bps", action="append", choices=FORMAL_COSTS_BPS, type=int
    )
    release_suite_parser.add_argument("--suite-key", default="v02_formal_release")
    release_suite_parser.add_argument("--version", type=int, default=1)
    release_suite_parser.add_argument("--required-warmup-observations", type=int, default=253)
    release_suite_parser.add_argument(
        "--defer-cohorts",
        action="store_true",
        help="Execute a resumable batch without publishing partial ranking cohorts",
    )
    release_suite_parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Concurrent experiment workers; defaults to single-worker execution",
    )
    release_suite_parser.set_defaults(
        handler=lambda args: _experiment_run_release_suite(
            tuple(args.target_path_artifact_id or ()),
            args.target_engine_artifact_id,
            args.expected_target_count,
            args.git_commit,
            args.dependency_lock_file,
            args.as_of,
            tuple(args.interval) if args.interval else None,
            tuple(args.cost_bps) if args.cost_bps else None,
            args.suite_key,
            args.version,
            args.required_warmup_observations,
            args.defer_cohorts,
            args.workers,
        )
    )

    for command in PLANNED_COMMANDS:
        if command.key in {
            "bootstrap",
            "data",
            "factor",
            "signal",
            "model",
            "strategy",
            "experiment",
            "artifact",
            "lineage",
            "api",
            "backup",
        }:
            continue
        command_parser = subparsers.add_parser(command.key, help=command.summary)
        command_parser.set_defaults(handler=lambda _args, item=command: _planned(item))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler = args.handler
    result: int = handler(args)
    return result


def run() -> NoReturn:
    try:
        exit_code = main()
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        exit_code = 2
    raise SystemExit(exit_code)


if __name__ == "__main__":
    run()
