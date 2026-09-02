from __future__ import annotations

import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pandas as pd
from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection, RowMapping

from style_rotation.catalog.historical_universe import (
    HistoricalMembershipSnapshot,
    HistoricalSp500UniversePublicationService,
    HistoricalSp500UniverseSpec,
    MembershipSecurityMapping,
)
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.calendar import CalendarPublicationService, XNYSCalendarGenerator
from style_rotation.data.dataset_gate import (
    DatasetGateAssessmentService,
    DatasetGateAssessmentSpec,
    DatasetGateEvidenceRef,
    DatasetGateFinding,
    DatasetGateUniformExclusion,
)
from style_rotation.data.etf.acquisition import DirectYahooChartAdapter
from style_rotation.data.refresh.cleaning import clean_yahoo_chart_payload
from style_rotation.data.refresh.contracts import load_daily_refresh_policy
from style_rotation.data.refresh.planning import (
    RefreshScopeSnapshot,
    RefreshStage,
    RefreshSubject,
    plan_incremental_refresh,
    provider_request,
)
from style_rotation.data.refresh.providers import YahooDailySeriesProvider
from style_rotation.data.refresh.repository import DailyRefreshRepository
from style_rotation.data.revision.contracts import publish_dataset_revision
from style_rotation.data.revision.publication import DatasetRevisionPublicationService
from style_rotation.data.revision.quality import assess_dataset_revision
from style_rotation.data.seed_import import (
    ExternalImportManifestService,
    ExternalImportManifestSpec,
    ExternalImportObjectSpec,
)
from style_rotation.data.yahoo_ingestion import (
    YahooIngestionPlanPublication,
    YahooIngestionPlanService,
    YahooIngestionPlanSpec,
)
from style_rotation.lineage.service import ArtifactService, DependencyInput
from style_rotation.runtime.current_stock_environment import (
    publish_current_stock_environment,
)
from style_rotation.runtime.product_input_refresh import ProductInputRefreshService

_DATASET_KEY = "us_sp500_historical_daily_free_research_v1"
_OVERLAY_START = date(2024, 1, 1)
_SCHEMA_FINGERPRINT = sha256_hexdigest(
    {"kind": "daily_bar", "storage": "v023_base_plus_overlay"}
)
_CLEANING_FINGERPRINT = sha256_hexdigest(
    {"key": "daily_market_total_return_ohlc", "version": "v0.23.2"}
)


def _provider_exclusion_start(baseline_coverage_end: date) -> date:
    """Exclude a failed overlay subject only after frozen fallback data ends."""

    return max(_OVERLAY_START, baseline_coverage_end + timedelta(days=1))


@dataclass(frozen=True, slots=True)
class _StockMember:
    security_id: uuid.UUID
    asset_id: uuid.UUID
    security_key: str
    symbol: str


@dataclass(frozen=True, slots=True)
class StockCurrentRefreshResult:
    refresh_run_id: uuid.UUID
    dataset_publication_id: uuid.UUID
    dataset_gate_assessment_id: uuid.UUID
    universe_history_id: uuid.UUID
    target_session: date
    member_count: int
    refreshed_member_count: int
    excluded_member_count: int


@dataclass(frozen=True, slots=True)
class _UniversePublicationRef:
    universe_history_id: uuid.UUID
    universe_history_artifact_id: uuid.UUID


class StockCurrentRefreshRuntime:
    """Publish a compact current stock overlay without copying the frozen baseline."""

    def __init__(self, engine: Engine, *, artifact_root: Path, worker_key: str) -> None:
        self._engine = engine
        self._root = artifact_root.resolve()
        self._worker = worker_key
        self._repository = DailyRefreshRepository(engine)

    def run_once(self, *, target_session: date) -> StockCurrentRefreshResult:
        baseline = self._baseline()
        members = self._members(cast(uuid.UUID, baseline["universe_history_id"]))
        calendar = self._calendar(target_session)
        scope = self._scope(members, calendar, target_session)
        generation_ordinal = self._next_generation_ordinal(
            scope.cycle(target_session).fingerprint
        )
        parent_revision_fingerprint = self._latest_revision_fingerprint()
        plan = plan_incremental_refresh(
            scope,
            target_session=target_session,
            watermarks={},
            policy=load_daily_refresh_policy(),
            parent_revision_fingerprint=parent_revision_fingerprint,
            generation_ordinal=generation_ordinal,
            refresh_mode=("backfill" if generation_ordinal == 1 else "late_revision"),
            dry_run=False,
        )
        scope_publication = self._repository.publish_scope(
            scope,
            dependencies=(
                DependencyInput(
                    baseline["scope_dataset_artifact_id"], "frozen_baseline", 0
                ),
            ),
        )
        run = self._repository.plan_run(plan, scope_id=scope_publication.refresh_scope_snapshot_id)
        if run.status is RefreshStage.COMPLETED:
            return self._completed_result(run.run_id)
        run = self._repository.claim(run.run_id, worker_key=self._worker, lease_seconds=7200)
        try:
            self._repository.transition(
                run.run_id, worker_key=self._worker, target=RefreshStage.ACQUIRING
            )
            frame, raw_artifact, failed, fetched_at = self._acquire(
                members, plan, scope_publication.artifact_id
            )
            self._repository.transition(
                run.run_id, worker_key=self._worker, target=RefreshStage.CLEANING
            )
            history, ledger_id = self._publish_history(
                baseline, members, target_session, raw_artifact, fetched_at
            )
            current_plan = self._publish_current_plan(
                baseline, history.universe_history_id, target_session
            )
            self._repository.transition(
                run.run_id, worker_key=self._worker, target=RefreshStage.QUALITY
            )
            quality_artifact, quality_report_id = self._publish_quality(
                baseline,
                calendar,
                target_session,
                raw_artifact,
                len(failed),
                current_plan,
            )
            dataset_id, dataset_artifact = self._publish_dataset(
                baseline,
                calendar,
                target_session,
                frame,
                raw_artifact,
                quality_artifact,
                quality_report_id,
                current_plan,
            )
            self._repository.transition(
                run.run_id, worker_key=self._worker, target=RefreshStage.GATING
            )
            gate = self._publish_gate(
                dataset_id=dataset_id,
                ledger_id=ledger_id,
                baseline=baseline,
                target_session=target_session,
                evidence_artifact=raw_artifact,
                failed=failed,
            )
            publish_current_stock_environment(
                self._engine,
                dataset_publication_id=dataset_id,
                dataset_gate_assessment_id=gate.dataset_gate_assessment_id,
                created_by=self._worker,
            )
            manifest = publish_dataset_revision(
                object_root=self._root / "revision_objects",
                manifest_root=self._root / "revision_manifests",
                dataset_key=_DATASET_KEY,
                asset_domain="stock",
                frame=frame,
                generation_fingerprint=plan.generation.fingerprint,
                schema_fingerprint=_SCHEMA_FINGERPRINT,
                cleaning_version_fingerprint=_CLEANING_FINGERPRINT,
                source_identity_by_asset={
                    str(member.asset_id): (sha256_hexdigest(member.symbol),)
                    for member in members
                },
            )
            expected = tuple(
                item.session_date
                for item in XNYSCalendarGenerator()
                .generate(manifest.coverage_start, manifest.coverage_end)
                .sessions
            )
            revision_quality = assess_dataset_revision(
                manifest=manifest,
                frame=frame.reset_index(),
                expected_sessions=expected,
            )
            revision = DatasetRevisionPublicationService(self._engine).publish(
                manifest=manifest,
                quality=revision_quality,
                refresh_run_id=run.run_id,
                dependencies=(
                    DependencyInput(dataset_artifact, "canonical_dataset", 0),
                    DependencyInput(raw_artifact, "current_market_evidence", 1),
                    DependencyInput(history.universe_history_artifact_id, "universe_history", 2),
                ),
            )
            self._repository.transition(
                run.run_id, worker_key=self._worker, target=RefreshStage.ACTIVATING
            )
            activation_service = DatasetRevisionPublicationService(self._engine)
            activation = None
            for channel in (
                "logical_current",
                "research_consumable",
                "product_consumable",
                "export_consumable",
            ):
                prior = self._latest_manifest(channel)
                activation = activation_service.activate(
                    publication=revision,
                    dataset_key=_DATASET_KEY,
                    channel_key=cast(Any, channel),
                    expected_prior_manifest_id=prior,
                    reason="activate current S&P stock overlay",
                    dataset_publication_id=(None if channel == "logical_current" else dataset_id),
                    gate_assessment_id=(
                        None
                        if channel == "logical_current"
                        else gate.dataset_gate_assessment_id
                    ),
                )
            assert activation is not None
            self._repository.record_activation(
                run.run_id,
                worker_key=self._worker,
                activation_id=activation.activation_id,
            )
            self._repository.transition(
                run.run_id, worker_key=self._worker, target=RefreshStage.PRODUCT_REFRESH
            )
            ProductInputRefreshService(self._engine).prepare_pending(
                observed_at=datetime.now(UTC), actor_key=self._worker
            )
            self._repository.transition(
                run.run_id, worker_key=self._worker, target=RefreshStage.COMPLETED
            )
            return StockCurrentRefreshResult(
                run.run_id,
                dataset_id,
                gate.dataset_gate_assessment_id,
                history.universe_history_id,
                target_session,
                len(members),
                len(members) - len(failed),
                len(failed),
            )
        except Exception as error:
            self._repository.fail(
                run.run_id,
                worker_key=self._worker,
                error_code=type(error).__name__,
                message=str(error),
            )
            raise

    def _baseline(self) -> RowMapping:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        """
                        SELECT base.dataset_publication_id AS base_dataset_id,
                               base.artifact_id AS dataset_artifact_id,
                               dataset.artifact_id AS scope_dataset_artifact_id,
                               base.coverage_start,base.coverage_end,base.row_count,
                               base.version_number,base.cleaning_version_id,
                               gate.universe_history_id,gate.universe_membership_ledger_id,
                               gate.universe_history_artifact_id,
                               history.universe_methodology_id,
                               methodology.methodology_key,
                               methodology.version_number AS methodology_version,
                               binding.yahoo_ingestion_plan_id,
                               binding.yahoo_ingestion_plan_artifact_id,
                               plan.data_series_version_id,
                               binding.price_semantics
                          FROM data.dataset_publication dataset
                          LEFT JOIN data.v023_dataset_overlay_binding overlay
                            ON overlay.overlay_dataset_publication_id=
                               dataset.dataset_publication_id
                          JOIN data.dataset_publication base
                            ON base.dataset_publication_id=COALESCE(
                               overlay.base_dataset_publication_id,
                               dataset.dataset_publication_id
                            )
                          JOIN data.v022_dataset_gate_assessment gate
                            ON gate.dataset_publication_id=dataset.dataset_publication_id
                          JOIN catalog.universe_history history
                            ON history.universe_history_id=gate.universe_history_id
                          JOIN catalog.universe_methodology methodology
                            ON methodology.universe_methodology_id=
                               history.universe_methodology_id
                          JOIN data.v022_security_market_dataset_binding binding
                            ON binding.dataset_publication_id=dataset.dataset_publication_id
                          JOIN data.v022_yahoo_ingestion_plan plan
                            ON plan.yahoo_ingestion_plan_id=binding.yahoo_ingestion_plan_id
                         WHERE dataset.dataset_key=:key
                         ORDER BY dataset.version_number DESC LIMIT 1
                        """
                    ),
                    {"key": _DATASET_KEY},
                )
                .mappings()
                .one()
            )
        return row

    def _members(self, history_id: uuid.UUID) -> tuple[_StockMember, ...]:
        with self._engine.connect() as connection:
            rows = tuple(
                connection.execute(
                    text(
                        """
                        WITH latest_release AS (
                          SELECT release.asset_registry_release_id
                            FROM catalog.asset_registry_release release
                            JOIN lineage.artifact artifact
                              ON artifact.artifact_id=release.artifact_id
                             AND artifact.status='published'
                           ORDER BY release.version_number DESC LIMIT 1
                        ), latest_snapshot AS (
                          SELECT snapshot.universe_snapshot_id
                            FROM catalog.universe_snapshot snapshot
                           WHERE snapshot.universe_history_id=:history
                           ORDER BY snapshot.effective_session DESC LIMIT 1
                        )
                        SELECT member.security_id,security.legacy_asset_id,
                               security.security_key,profile.symbol
                          FROM latest_snapshot snapshot
                          JOIN catalog.universe_snapshot_member member
                            ON member.universe_snapshot_id=snapshot.universe_snapshot_id
                          JOIN catalog.security security
                            ON security.security_id=member.security_id
                          JOIN catalog.security_profile profile
                            ON profile.security_id=security.security_id
                           AND profile.asset_registry_release_id=
                               (SELECT asset_registry_release_id FROM latest_release)
                         WHERE security.legacy_asset_id IS NOT NULL
                           AND profile.symbol IS NOT NULL
                         ORDER BY security.security_key
                        """
                    ),
                    {"history": history_id},
                ).mappings()
            )
        return tuple(
            _StockMember(
                row["security_id"],
                row["legacy_asset_id"],
                str(row["security_key"]),
                str(row["symbol"]),
            )
            for row in rows
        )

    def _calendar(self, target: date) -> RowMapping:
        with self._engine.connect() as connection:
            existing = connection.execute(
                text(
                    """
                    SELECT version.calendar_version_id,version.artifact_id
                      FROM catalog.calendar_version version
                      JOIN catalog.calendar_definition definition
                        ON definition.calendar_definition_id=
                           version.calendar_definition_id
                      JOIN lineage.artifact artifact
                        ON artifact.artifact_id=version.artifact_id
                     WHERE definition.calendar_key='XNYS'
                       AND version.coverage_start=:start
                       AND version.coverage_end=:target
                       AND artifact.status='published'
                     ORDER BY version.version_number DESC
                     LIMIT 1
                    """
                ),
                {"start": date(2004, 12, 31), "target": target},
            ).mappings().one_or_none()
            if existing is not None:
                return existing
            version = int(
                connection.scalar(
                    text(
                        "SELECT COALESCE(max(version_number),0)+1 FROM "
                        "catalog.calendar_version version JOIN "
                        "catalog.calendar_definition definition ON "
                        "definition.calendar_definition_id=version.calendar_definition_id "
                        "WHERE definition.calendar_key='XNYS'"
                    )
                )
            )
        publication = CalendarPublicationService(self._engine).publish(
            XNYSCalendarGenerator().generate(date(2004, 12, 31), target),
            version_number=version,
        )
        with self._engine.connect() as connection:
            return connection.execute(
                    text(
                        "SELECT calendar_version_id,artifact_id FROM "
                        "catalog.calendar_version WHERE artifact_id=:artifact"
                    ),
                    {"artifact": publication.artifact_id},
                ).mappings().one()

    def _scope(
        self, members: tuple[_StockMember, ...], calendar: RowMapping, target: date
    ) -> RefreshScopeSnapshot:
        provider = YahooDailySeriesProvider(adapter=DirectYahooChartAdapter())
        return RefreshScopeSnapshot(
            dataset_key=_DATASET_KEY,
            asset_domain="stock",
            subjects=tuple(
                RefreshSubject(
                    subject_key=str(member.security_id),
                    subject_type="security",
                    provider_key=provider.provider_key,
                    provider_symbol=member.symbol,
                    cold_start=_OVERLAY_START,
                    required_history_sessions=504,
                )
                for member in members
            ),
            availability_policy_fingerprint=load_daily_refresh_policy().fingerprint,
            provider_contract_fingerprint=provider.contract_fingerprint,
            cleaning_version_fingerprint=_CLEANING_FINGERPRINT,
            calendar_version_fingerprint=sha256_hexdigest(
                {"calendar_version_id": str(calendar["calendar_version_id"]), "end": target}
            ),
        )

    def _acquire(
        self,
        members: tuple[_StockMember, ...],
        plan: Any,
        scope_artifact_id: uuid.UUID,
    ) -> tuple[pd.DataFrame, uuid.UUID, tuple[uuid.UUID, ...], datetime]:
        del scope_artifact_id
        provider = YahooDailySeriesProvider(adapter=DirectYahooChartAdapter())
        by_security = {str(item.security_id): item for item in members}
        frames: list[pd.DataFrame] = []
        raw_items: list[dict[str, object]] = []
        failed: list[uuid.UUID] = []
        fetched_at = datetime.now(UTC)
        raw_root = self._root / "stock_raw"
        raw_root.mkdir(parents=True, exist_ok=True)
        def fetch_one(acquisition: Any) -> tuple[Any, Any]:
            return acquisition, provider.fetch(provider_request(acquisition))

        with ThreadPoolExecutor(max_workers=12) as executor:
            futures = {
                executor.submit(fetch_one, acquisition): acquisition
                for acquisition in plan.acquisition_slices
            }
            outcomes: list[tuple[Any, Any | None, Exception | None]] = []
            for future in as_completed(futures):
                acquisition = futures[future]
                try:
                    _, response = future.result()
                    outcomes.append((acquisition, response, None))
                except Exception as error:
                    outcomes.append((acquisition, None, error))
        for acquisition, response_value, acquisition_error in sorted(
            outcomes, key=lambda item: item[0].subject_key
        ):
            member = by_security[acquisition.subject_key]
            try:
                if acquisition_error is not None or response_value is None:
                    raise acquisition_error or RuntimeError("Yahoo response is missing")
                response = response_value
                payload_hash = hashlib.sha256(response.payload).hexdigest()
                target = raw_root / payload_hash[:2] / f"{payload_hash}.json"
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    target.write_bytes(response.payload)
                frames.append(
                    clean_yahoo_chart_payload(
                        response.payload,
                        symbol=member.symbol,
                        asset_id=str(member.asset_id),
                        security_id=str(member.security_id),
                        as_of_at=response.as_of_at,
                    )
                )
                fetched_at = max(fetched_at, response.fetched_at)
                raw_items.append(
                    {
                        "security_id": str(member.security_id),
                        "symbol": member.symbol,
                        "payload_hash": payload_hash,
                        "storage_uri": target.relative_to(self._root).as_posix(),
                        "fetched_at": response.fetched_at.isoformat(),
                    }
                )
            except Exception as error:
                failed.append(member.security_id)
                raw_items.append(
                    {
                        "security_id": str(member.security_id),
                        "symbol": member.symbol,
                        "error_type": type(error).__name__,
                        "error": str(error),
                    }
                )
        if len(frames) < 100:
            raise RuntimeError("current stock acquisition returned too few usable members")
        frame = pd.concat(frames).sort_index()
        document = {
            "contract_version": "v0.23.stock_current_acquisition.v1",
            "dataset_key": _DATASET_KEY,
            "items": raw_items,
            "success_count": len(frames),
            "failure_count": len(failed),
        }
        artifact = ArtifactService(self._engine).publish(
            artifact_type="v023_stock_current_acquisition",
            artifact_key=(
                f"{_DATASET_KEY}:{plan.cycle.target_session}:"
                f"{sha256_hexdigest(document)[:16]}"
            ),
            version_number=1,
            semantic_payload={
                "dataset_key": _DATASET_KEY,
                "target_session": plan.cycle.target_session,
                "success_count": len(frames),
                "failure_count": len(failed),
            },
            content_payload=document,
            reason="publish current stock Yahoo acquisition evidence",
            deterministic_artifact_id=True,
        )
        return frame, artifact.artifact_id, tuple(failed), fetched_at

    def _publish_history(
        self,
        baseline: RowMapping,
        members: tuple[_StockMember, ...],
        target: date,
        raw_artifact: uuid.UUID,
        fetched_at: datetime,
    ) -> tuple[Any, uuid.UUID]:
        with self._engine.connect() as connection:
            existing = connection.execute(
                text(
                    """
                    SELECT history.universe_history_id,
                           history.artifact_id AS universe_history_artifact_id,
                           ledger.universe_membership_ledger_id
                      FROM data.v022_yahoo_ingestion_plan plan
                      JOIN catalog.universe_history history
                        ON history.universe_history_id=plan.universe_history_id
                      JOIN catalog.v022_universe_history_ledger_binding binding
                        ON binding.universe_history_id=history.universe_history_id
                      JOIN catalog.v022_universe_membership_ledger ledger
                        ON ledger.universe_membership_ledger_id=
                           binding.universe_membership_ledger_id
                      JOIN lineage.artifact plan_artifact
                        ON plan_artifact.artifact_id=plan.artifact_id
                      JOIN lineage.artifact ledger_artifact
                        ON ledger_artifact.artifact_id=ledger.artifact_id
                      JOIN lineage.artifact history_artifact
                        ON history_artifact.artifact_id=history.artifact_id
                     WHERE plan.plan_key=:plan_key
                       AND plan.version_number=1
                       AND plan_artifact.status='published'
                       AND ledger_artifact.status='published'
                       AND history_artifact.status='published'
                     LIMIT 1
                    """
                ),
                {"plan_key": f"us_sp500_current_overlay_{target:%Y%m%d}"},
            ).mappings().one_or_none()
            if existing is None:
                existing = connection.execute(
                    text(
                        """
                        SELECT history.universe_history_id,
                               history.artifact_id AS universe_history_artifact_id,
                               ledger.universe_membership_ledger_id
                          FROM catalog.v022_universe_membership_ledger ledger
                          JOIN catalog.v022_universe_history_ledger_binding binding
                            ON binding.universe_membership_ledger_id=
                               ledger.universe_membership_ledger_id
                          JOIN catalog.universe_history history
                            ON history.universe_history_id=binding.universe_history_id
                          JOIN lineage.artifact ledger_artifact
                            ON ledger_artifact.artifact_id=ledger.artifact_id
                          JOIN lineage.artifact history_artifact
                            ON history_artifact.artifact_id=history.artifact_id
                         WHERE ledger.universe_key='sp500_historical_free_research_v1'
                           AND ledger.coverage_end=:target
                           AND ledger.research_tier='rankable_research'
                           AND ledger_artifact.status='published'
                           AND history_artifact.status='published'
                         ORDER BY ledger.version_number DESC
                         LIMIT 1
                        """
                    ),
                    {"target": target},
                ).mappings().one_or_none()
        if existing is not None:
            return (
                _UniversePublicationRef(
                    cast(uuid.UUID, existing["universe_history_id"]),
                    cast(uuid.UUID, existing["universe_history_artifact_id"]),
                ),
                cast(uuid.UUID, existing["universe_membership_ledger_id"]),
            )
        with self._engine.connect() as connection:
            snapshot_rows = tuple(
                connection.execute(
                    text(
                        """
                        SELECT snapshot.effective_session,member.security_id,
                               security.security_key
                          FROM catalog.universe_snapshot snapshot
                          JOIN catalog.universe_snapshot_member member
                            ON member.universe_snapshot_id=snapshot.universe_snapshot_id
                          JOIN catalog.security security
                            ON security.security_id=member.security_id
                         WHERE snapshot.universe_history_id=:history
                         ORDER BY snapshot.effective_session,security.security_key
                        """
                    ),
                    {"history": baseline["universe_history_id"]},
                ).mappings()
            )
        grouped: dict[date, list[tuple[str, uuid.UUID]]] = {}
        for row in snapshot_rows:
            grouped.setdefault(row["effective_session"], []).append(
                (str(row["security_key"]), row["security_id"])
            )
        grouped[target] = [(item.security_key, item.security_id) for item in members]
        payload = json.dumps(
            {key.isoformat(): [item[0] for item in value] for key, value in grouped.items()},
            sort_keys=True,
        ).encode()
        digest = hashlib.sha256(payload).hexdigest()
        with self._engine.connect() as connection:
            manifest_version = int(
                connection.scalar(
                    text(
                        "SELECT COALESCE(max(version_number),0)+1 FROM "
                        "data.v022_external_import_manifest WHERE "
                        "manifest_key='sp500_current_membership'"
                    )
                )
            )
            universe_version = int(
                connection.scalar(
                    text(
                        "SELECT COALESCE(max(version_number),0)+1 FROM "
                        "catalog.v022_universe_membership_ledger WHERE "
                        "universe_key='sp500_historical_free_research_v1'"
                    )
                )
            )
        imported = ExternalImportManifestService(self._engine).publish(
            ExternalImportManifestSpec(
                manifest_key="sp500_current_membership",
                version_number=manifest_version,
                source_project_key="migratory_bird_current_data",
                source_release_key=target.isoformat(),
                objects=(
                    ExternalImportObjectSpec(
                        object_role="membership",
                        logical_key="membership/sp500_current.json",
                        media_type="application/json",
                        content_sha256=digest,
                        size_bytes=len(payload),
                        source_uri=f"content://sha256/{digest}",
                        license_key="internal-research-derived",
                        # The generated manifest object is content-addressed and
                        # reproduced from the already verified historical ledger.
                        # The carry-forward nature of the new snapshot remains
                        # explicit on the snapshot itself via evidence_status.
                        provenance_status="verified",
                        usage_scope="local_research",
                        provider_key="baseline-carry-forward",
                        metadata={"as_of": target.isoformat(), "member_count": len(members)},
                    ),
                ),
                created_by=self._worker,
            )
        )
        all_mappings = {
            (symbol, security_id)
            for values in grouped.values()
            for symbol, security_id in values
        }
        publication = HistoricalSp500UniversePublicationService(self._engine).publish(
            HistoricalSp500UniverseSpec(
                external_import_manifest_artifact_id=imported.artifact_id,
                source_object_logical_key="membership/sp500_current.json",
                universe_key="sp500_historical_free_research_v1",
                version_number=universe_version,
                methodology_key=str(baseline["methodology_key"]),
                methodology_version=int(baseline["methodology_version"]),
                research_tier="rankable_research",
                snapshots=tuple(
                    HistoricalMembershipSnapshot(
                        effective_session=session,
                        source_row_number=index + 2,
                        source_symbols=tuple(symbol for symbol, _ in values),
                        announced_at=(fetched_at if session == target else None),
                        evidence_status=("estimated" if session == target else "confirmed"),
                        reason_code=(
                            "current_membership_baseline_carry_forward"
                            if session == target
                            else "replayed_historical_snapshot"
                        ),
                    )
                    for index, (session, values) in enumerate(sorted(grouped.items()))
                ),
                mappings=tuple(
                    MembershipSecurityMapping(symbol, security_id)
                    for symbol, security_id in sorted(all_mappings, key=lambda item: item[0])
                ),
                data_cutoff_at=fetched_at,
                published_at=max(fetched_at, datetime.now(UTC)),
                created_by=self._worker,
                reuse_universe_methodology_id=baseline["universe_methodology_id"],
            )
        )
        with self._engine.connect() as connection:
            ledger_id = connection.scalar(
                text(
                    "SELECT universe_membership_ledger_id FROM "
                    "catalog.v022_universe_history_ledger_binding WHERE "
                    "universe_history_id=:history"
                ),
                {"history": publication.universe_history_id},
            )
        return publication, cast(uuid.UUID, ledger_id)

    def _publish_current_plan(
        self,
        baseline: RowMapping,
        universe_history_id: uuid.UUID,
        target: date,
    ) -> YahooIngestionPlanPublication:
        return YahooIngestionPlanService(self._engine).publish(
            YahooIngestionPlanSpec(
                plan_key=f"us_sp500_current_overlay_{target:%Y%m%d}",
                version_number=1,
                universe_history_id=universe_history_id,
                data_series_version_id=cast(
                    uuid.UUID, baseline["data_series_version_id"]
                ),
                coverage_start=_OVERLAY_START,
                coverage_end=target,
                created_by=self._worker,
            )
        )

    def _publish_quality(
        self,
        baseline: RowMapping,
        calendar: RowMapping,
        target: date,
        raw_artifact: uuid.UUID,
        failure_count: int,
        current_plan: YahooIngestionPlanPublication,
    ) -> tuple[uuid.UUID, uuid.UUID]:
        del baseline
        evidence_suffix = raw_artifact.hex[:12]
        report_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.23:stock-current-quality:{target}:{raw_artifact}",
        )
        document = {
            "contract_version": "v0.23.stock_current_quality.v1",
            "target_session": target.isoformat(),
            "failure_count": failure_count,
            "current_market_evidence_artifact_id": str(raw_artifact),
            "yahoo_ingestion_plan_id": str(current_plan.yahoo_ingestion_plan_id),
        }

        def writer(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    """
                    INSERT INTO data.v022_security_market_quality_report (
                      security_market_quality_report_id,artifact_id,
                      yahoo_ingestion_plan_id,yahoo_ingestion_plan_artifact_id,
                      calendar_version_id,calendar_artifact_id,report_key,version_number,
                      research_tier,error_count,warning_count,unavailable_segment_count,
                      report_document,report_fingerprint,created_by
                    ) VALUES (
                      :id,:artifact,:plan,:plan_artifact,:calendar,:calendar_artifact,
                      :key,1,'rankable_research',0,:warnings,:warnings,
                      CAST(:document AS jsonb),:fingerprint,:created_by
                    )
                    """
                ),
                {
                    "id": report_id,
                    "artifact": artifact_id,
                    "plan": current_plan.yahoo_ingestion_plan_id,
                    "plan_artifact": current_plan.artifact_id,
                    "calendar": calendar["calendar_version_id"],
                    "calendar_artifact": calendar["artifact_id"],
                    "key": (
                        f"{_DATASET_KEY}__current_quality_"
                        f"{target:%Y%m%d}_{evidence_suffix}"
                    ),
                    "warnings": failure_count,
                    "document": json.dumps(document, sort_keys=True),
                    "fingerprint": sha256_hexdigest(document),
                    "created_by": self._worker,
                },
            )

        artifact = ArtifactService(self._engine).publish(
            artifact_type="v022_security_market_quality_report",
            artifact_key=(
                "v022_security_market_quality_report__"
                f"{_DATASET_KEY}__current_quality_"
                f"{target:%Y%m%d}_{evidence_suffix}"
            ),
            version_number=1,
            semantic_payload=document,
            content_payload=document,
            dependencies=(
                DependencyInput(current_plan.artifact_id, "yahoo_ingestion_plan", 0),
                DependencyInput(calendar["artifact_id"], "calendar_version", 1),
            ),
            reason="publish current stock overlay quality report",
            draft_writer=writer,
        )
        return artifact.artifact_id, report_id

    def _publish_dataset(
        self,
        baseline: RowMapping,
        calendar: RowMapping,
        target: date,
        frame: pd.DataFrame,
        raw_artifact: uuid.UUID,
        quality_artifact: uuid.UUID,
        quality_report_id: uuid.UUID,
        current_plan: YahooIngestionPlanPublication,
    ) -> tuple[uuid.UUID, uuid.UUID]:
        with self._engine.connect() as connection:
            existing = connection.execute(
                text(
                    """
                    SELECT dataset.dataset_publication_id,dataset.artifact_id
                      FROM data.dataset_publication dataset
                      JOIN data.v023_dataset_overlay_binding overlay
                        ON overlay.overlay_dataset_publication_id=
                           dataset.dataset_publication_id
                      JOIN lineage.artifact artifact
                        ON artifact.artifact_id=dataset.artifact_id
                     WHERE dataset.dataset_key=:key
                       AND dataset.coverage_end=:target
                       AND overlay.base_dataset_publication_id=:base
                       AND overlay.overlay_start=:overlay_start
                       AND overlay.binding_document->>'cleaning_version_fingerprint'=
                           :cleaning_fingerprint
                       AND artifact.status='published'
                     ORDER BY dataset.version_number DESC
                     LIMIT 1
                    """
                ),
                {
                    "key": _DATASET_KEY,
                    "target": target,
                    "base": baseline["base_dataset_id"],
                    "overlay_start": _OVERLAY_START,
                    "cleaning_fingerprint": _CLEANING_FINGERPRINT,
                },
            ).mappings().one_or_none()
            if existing is not None:
                self._refresh_daily_bar_statistics()
                return (
                    cast(uuid.UUID, existing["dataset_publication_id"]),
                    cast(uuid.UUID, existing["artifact_id"]),
                )
            version = int(
                connection.scalar(
                    text(
                        "SELECT COALESCE(max(version_number),0)+1 FROM "
                        "data.dataset_publication WHERE dataset_key=:key"
                    ),
                    {"key": _DATASET_KEY},
                )
            )
        dataset_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            (
                f"bird:v0.23:stock-overlay:{target}:{frame.shape[0]}:"
                f"{_CLEANING_FINGERPRINT}"
            ),
        )
        new_rows = frame.index.get_level_values("session_date") > pd.Timestamp(
            baseline["coverage_end"]
        )
        logical_rows = int(baseline["row_count"]) + int(new_rows.sum())
        document = {
            "contract_version": "v0.23.dataset_overlay.v1",
            "dataset_key": _DATASET_KEY,
            "version_number": version,
            "base_dataset_publication_id": str(baseline["base_dataset_id"]),
            "overlay_start": _OVERLAY_START.isoformat(),
            "coverage_end": target.isoformat(),
            "overlay_row_count": len(frame),
            "logical_row_count": logical_rows,
            "cleaning_version_fingerprint": _CLEANING_FINGERPRINT,
        }
        fingerprint = sha256_hexdigest(document)

        def writer(connection: Connection, artifact_id: uuid.UUID) -> None:
            connection.execute(
                text(
                    """
                    INSERT INTO data.dataset_publication (
                      dataset_publication_id,artifact_id,cleaning_version_id,
                      calendar_version_id,dataset_key,version_number,dataset_kind,
                      value_kind,coverage_start,coverage_end,row_count
                    ) VALUES (
                      :id,:artifact,:cleaning,:calendar,:key,:version,'canonical',
                      'daily_bar',:start,:end,:rows
                    )
                    """
                ),
                {
                    "id": dataset_id,
                    "artifact": artifact_id,
                    "cleaning": baseline["cleaning_version_id"],
                    "calendar": calendar["calendar_version_id"],
                    "key": _DATASET_KEY,
                    "version": version,
                    "start": baseline["coverage_start"],
                    "end": target,
                    "rows": logical_rows,
                },
            )
            connection.execute(
                text(
                    "INSERT INTO data.v023_dataset_overlay_binding ("
                    "overlay_dataset_publication_id,base_dataset_publication_id,"
                    "overlay_start,binding_document,binding_fingerprint) VALUES ("
                    ":overlay,:base,:start,CAST(:document AS jsonb),:fingerprint)"
                ),
                {
                    "overlay": dataset_id,
                    "base": baseline["base_dataset_id"],
                    "start": _OVERLAY_START,
                    "document": json.dumps(document, sort_keys=True),
                    "fingerprint": fingerprint,
                },
            )
            insert = text(
                """
                INSERT INTO data.daily_bar (
                  dataset_publication_id,asset_id,session_date,open_raw,high_raw,low_raw,
                  close_raw,adj_close,open_adj,high_adj,low_adj,close_adj,
                  adjustment_factor,volume_raw
                ) VALUES (
                  :dataset,:asset,:session,:open_raw,:high_raw,:low_raw,:close_raw,
                  :close_adj,:open_adj,:high_adj,:low_adj,:close_adj,:factor,:volume
                )
                """
            )
            payload = _daily_bar_insert_payload(
                frame,
                dataset_publication_id=dataset_id,
                target_session=target,
            )
            for offset in range(0, len(payload), 10_000):
                connection.execute(insert, payload[offset : offset + 10_000])
            binding_document = {
                "contract_version": "v0.22.security_market_dataset_binding.v1",
                "dataset_key": _DATASET_KEY,
                "version_number": version,
                "yahoo_ingestion_plan_id": str(current_plan.yahoo_ingestion_plan_id),
                "quality_report_artifact_id": str(quality_artifact),
                "price_semantics": baseline["price_semantics"],
                "historical_pit_claimed": False,
                "research_tier": "rankable_research",
                "market_gap_policy": "free_source_warning",
                "overlay_contract": document,
            }
            connection.execute(
                text(
                    """
                    INSERT INTO data.v022_security_market_dataset_binding (
                      dataset_publication_id,dataset_artifact_id,yahoo_ingestion_plan_id,
                      yahoo_ingestion_plan_artifact_id,security_market_quality_report_id,
                      quality_report_artifact_id,price_semantics,historical_pit_claimed,
                      research_tier,binding_document,binding_fingerprint
                    ) VALUES (
                      :dataset,:artifact,:plan,:plan_artifact,:report,:report_artifact,
                      :semantics,false,'rankable_research',CAST(:document AS jsonb),
                      :fingerprint
                    )
                    """
                ),
                {
                    "dataset": dataset_id,
                    "artifact": artifact_id,
                    "plan": current_plan.yahoo_ingestion_plan_id,
                    "plan_artifact": current_plan.artifact_id,
                    "report": quality_report_id,
                    "report_artifact": quality_artifact,
                    "semantics": baseline["price_semantics"],
                    "document": json.dumps(binding_document, sort_keys=True),
                    "fingerprint": sha256_hexdigest(binding_document),
                },
            )

        artifact = ArtifactService(self._engine).publish(
            artifact_type="dataset_publication",
            artifact_key=_DATASET_KEY,
            version_number=version,
            semantic_payload=document,
            content_payload={
                **document,
                "frame_hash": hashlib.sha256(
                    frame.reset_index().to_csv(index=False).encode("utf-8")
                ).hexdigest(),
            },
            dependencies=(
                DependencyInput(baseline["dataset_artifact_id"], "base_dataset", 0),
                DependencyInput(raw_artifact, "current_market_evidence", 1),
                DependencyInput(calendar["artifact_id"], "calendar_version", 2),
                DependencyInput(quality_artifact, "quality_report", 3),
                DependencyInput(
                    current_plan.artifact_id,
                    "yahoo_ingestion_plan",
                    4,
                ),
            ),
            reason="publish compact current stock Dataset overlay",
            draft_writer=writer,
        )
        self._refresh_daily_bar_statistics()
        return dataset_id, artifact.artifact_id

    def _refresh_daily_bar_statistics(self) -> None:
        """Make a newly appended Dataset visible to the planner before activation."""

        with self._engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as connection:
            connection.execute(
                text(
                    "ANALYZE data.daily_bar "
                    "(dataset_publication_id,asset_id,session_date)"
                )
            )

    def _publish_gate(
        self,
        *,
        dataset_id: uuid.UUID,
        ledger_id: uuid.UUID,
        baseline: RowMapping,
        target_session: date,
        evidence_artifact: uuid.UUID,
        failed: tuple[uuid.UUID, ...],
    ) -> Any:
        gate_key = "us_sp500_current_overlay_gate_daily"
        with self._engine.connect() as connection:
            gate_version = int(
                connection.scalar(
                    text(
                        "SELECT COALESCE(max(version_number),0)+1 FROM "
                        "data.v022_dataset_gate_assessment WHERE gate_key=:key"
                    ),
                    {"key": gate_key},
                )
            )
        # The dataset quality report is already a mandatory fixed Gate input.
        # Supplying it again as optional evidence violates the immutable Gate
        # contract, so findings reference the independently published raw
        # acquisition evidence instead.
        evidence = (DatasetGateEvidenceRef(evidence_artifact, "supporting_evidence"),)
        findings = [
            DatasetGateFinding(
                "historical_membership_retrospective",
                "membership",
                "warning",
                "none",
                "warning",
                evidence_artifact_id=evidence_artifact,
            ),
            DatasetGateFinding(
                "retrospective_price_snapshot",
                "data_provenance",
                "warning",
                "none",
                "warning",
                evidence_artifact_id=evidence_artifact,
            ),
            DatasetGateFinding(
                "current_membership_baseline_carry_forward",
                "membership",
                "warning",
                "none",
                "warning",
                evidence_artifact_id=evidence_artifact,
            ),
        ]
        findings.extend(
            DatasetGateFinding(
                "current_provider_unavailable",
                "uniform_exclusion",
                "warning",
                "none",
                "warning",
                security_id=security_id,
                evidence_artifact_id=evidence_artifact,
            )
            for security_id in failed
        )
        exclusion_start = _provider_exclusion_start(baseline["coverage_end"])
        return DatasetGateAssessmentService(self._engine).publish(
            DatasetGateAssessmentSpec(
                dataset_publication_id=dataset_id,
                universe_membership_ledger_id=ledger_id,
                gate_key=gate_key,
                version_number=gate_version,
                assessed_coverage_start=baseline["coverage_start"],
                assessed_coverage_end=target_session,
                ranking_eligibility="rankable_research",
                product_eligibility="eligible_with_warnings",
                evidence=evidence,
                findings=tuple(findings),
                uniform_exclusions=tuple(
                    DatasetGateUniformExclusion(
                        security_id,
                        exclusion_start,
                        target_session,
                        "current_provider_unavailable",
                        evidence_artifact,
                    )
                    for security_id in failed
                    if exclusion_start <= target_session
                ),
                created_by=self._worker,
            )
        )

    def _latest_manifest(self, channel: str) -> uuid.UUID | None:
        with self._engine.connect() as connection:
            value = connection.scalar(
                text(
                    "SELECT dataset_revision_manifest_id FROM "
                    "data.v023_dataset_channel_activation WHERE dataset_key=:key AND "
                    "channel_key=:channel ORDER BY sequence_number DESC LIMIT 1"
                ),
                {"key": _DATASET_KEY, "channel": channel},
            )
        return cast(uuid.UUID | None, value)

    def _latest_revision_fingerprint(self) -> str | None:
        with self._engine.connect() as connection:
            value = connection.scalar(
                text(
                    "SELECT manifest.revision_fingerprint FROM "
                    "data.v023_dataset_channel_activation activation JOIN "
                    "data.v023_dataset_revision_manifest manifest ON "
                    "manifest.dataset_revision_manifest_id="
                    "activation.dataset_revision_manifest_id WHERE "
                    "activation.dataset_key=:key AND "
                    "activation.channel_key='logical_current' ORDER BY "
                    "activation.sequence_number DESC LIMIT 1"
                ),
                {"key": _DATASET_KEY},
            )
            if value is None:
                value = connection.scalar(
                    text(
                        "SELECT artifact.semantic_fingerprint FROM "
                        "data.dataset_publication dataset JOIN lineage.artifact artifact "
                        "ON artifact.artifact_id=dataset.artifact_id WHERE "
                        "dataset.dataset_key=:key AND artifact.status='published' "
                        "ORDER BY dataset.version_number DESC LIMIT 1"
                    ),
                    {"key": _DATASET_KEY},
                )
        return cast(str | None, value)

    def _next_generation_ordinal(self, cycle_fingerprint: str) -> int:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT generation_ordinal,status FROM ops.v023_data_refresh_run "
                        "WHERE cycle_fingerprint=:cycle ORDER BY generation_ordinal DESC "
                        "LIMIT 1"
                    ),
                    {"cycle": cycle_fingerprint},
                )
                .mappings()
                .one_or_none()
            )
        if row is None:
            return 1
        if row["status"] == "completed":
            return int(row["generation_ordinal"])
        return int(row["generation_ordinal"]) + 1

    def _completed_result(self, run_id: uuid.UUID) -> StockCurrentRefreshResult:
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    """
                    SELECT activation.dataset_publication_id,
                           activation.gate_assessment_id,gate.universe_history_id,
                           run.target_session,dataset.row_count
                      FROM ops.v023_data_refresh_run run
                      JOIN data.v023_dataset_channel_activation activation
                        ON activation.activation_id=run.activation_event_id
                      JOIN data.v022_dataset_gate_assessment gate
                        ON gate.dataset_gate_assessment_id=activation.gate_assessment_id
                      JOIN data.dataset_publication dataset
                        ON dataset.dataset_publication_id=activation.dataset_publication_id
                     WHERE run.data_refresh_run_id=:run
                    """
                ),
                {"run": run_id},
            ).mappings().one()
        return StockCurrentRefreshResult(
            run_id,
            row["dataset_publication_id"],
            row["gate_assessment_id"],
            row["universe_history_id"],
            row["target_session"],
            int(row["row_count"]),
            int(row["row_count"]),
            0,
        )


def _daily_bar_insert_payload(
    frame: pd.DataFrame,
    *,
    dataset_publication_id: uuid.UUID,
    target_session: date,
) -> list[dict[str, object]]:
    """Project the canonical split-normalized panel onto ``data.daily_bar``.

    ``open_raw``/``high_raw``/``low_raw`` have always used Yahoo's
    provider-split-normalized axis.  ``close_raw`` must use that same axis;
    persisting the reconstructed as-traded close here breaks the invariant
    ``close_adj == close_raw * adjustment_factor`` around split sessions.
    """

    rows = frame.reset_index()
    return [
        {
            "dataset": dataset_publication_id,
            "asset": uuid.UUID(str(row.asset_id)),
            "session": pd.Timestamp(row.session_date).date(),
            "open_raw": float(row.open_provider_split_adj),
            "high_raw": float(row.high_provider_split_adj),
            "low_raw": float(row.low_provider_split_adj),
            "close_raw": float(row.close_provider_split_adj),
            "open_adj": float(row.open_adj),
            "high_adj": float(row.high_adj),
            "low_adj": float(row.low_adj),
            "close_adj": float(row.close_adj),
            "factor": float(row.adjustment_factor),
            "volume": int(row.volume_raw or 0),
        }
        for row in rows.itertuples(index=False)
        if pd.Timestamp(row.session_date).date() <= target_session
    ]
