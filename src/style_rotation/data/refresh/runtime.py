from __future__ import annotations

import gzip
import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, cast

import pandas as pd
from sqlalchemy import Engine, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.consumer.exact20_environment import (
    Exact20ConsumerEnvironmentService,
)
from style_rotation.data.consumer.exact20_materialization import (
    Exact20ConsumerMaterialization,
    Exact20ConsumerMaterializationService,
)
from style_rotation.data.etf.manifest import Exact20EtfManifest, load_exact20_etf_manifest
from style_rotation.data.refresh.cleaning import (
    clean_yahoo_chart_payload,
    merge_canonical_increment,
    rebuild_total_return_adjustment,
)
from style_rotation.data.refresh.contracts import load_daily_refresh_policy
from style_rotation.data.refresh.current_pricing import (
    CurrentPriceObservation,
    CurrentPricingPublication,
    CurrentPricingPublicationService,
    CurrentPricingSnapshot,
)
from style_rotation.data.refresh.orchestrator import (
    DailyRefreshHooks,
    DailyRefreshOrchestrator,
)
from style_rotation.data.refresh.planning import (
    DailyRefreshPlan,
    RefreshScopeSnapshot,
    RefreshSubject,
    plan_incremental_refresh,
)
from style_rotation.data.refresh.providers import (
    DailySeriesProviderRegistry,
    YahooDailySeriesProvider,
)
from style_rotation.data.refresh.raw_snapshot import (
    DailyRawAcquisitionRunner,
    DailyRawSnapshotPublication,
    DailyRawSnapshotService,
)
from style_rotation.data.refresh.repository import (
    DailyRefreshRepository,
    DataRefreshRunRecord,
)
from style_rotation.data.refresh.reserve import DailyReserveRefreshService
from style_rotation.data.revision.contracts import (
    DatasetRevisionManifest,
    load_dataset_revision_manifest,
    publish_dataset_revision,
    resolve_dataset_revision,
)
from style_rotation.data.revision.publication import (
    DatasetChannelActivation,
    DatasetRevisionPublication,
    DatasetRevisionPublicationService,
)
from style_rotation.data.revision.quality import (
    RevisionQualityReport,
    assess_dataset_revision,
)
from style_rotation.lineage.service import DependencyInput
from style_rotation.runtime.product_input_refresh import ProductInputRefreshService

_CLEANING_VERSION = sha256_hexdigest(
    {
        "key": "daily_market_total_return_ohlc",
        "version": "v0.23.1",
        "provider_adj_close": "reconciliation_evidence_only",
        "cash_actions": "full_history_rebuild",
    }
)
_SCHEMA_FINGERPRINT = sha256_hexdigest(
    {
        "index": ["asset_id", "session_date"],
        "research": ["open_adj", "high_adj", "low_adj", "close_adj"],
        "pricing": ["close_raw"],
        "actions": ["dividend_raw", "capital_gain_raw", "split_ratio_raw"],
    }
)
RefreshMode = Literal["normal", "late_revision", "reconciliation", "backfill"]


@dataclass(frozen=True, slots=True)
class DailyCanonicalCandidate:
    manifest: DatasetRevisionManifest
    frame: pd.DataFrame
    raw_publications: tuple[DailyRawSnapshotPublication, ...]
    publication: DatasetRevisionPublication | None = None
    pricing: CurrentPricingPublication | None = None


@dataclass(frozen=True, slots=True)
class DailyLogicalGate:
    report: RevisionQualityReport

    @property
    def accepted(self) -> bool:
        return self.report.blocker_count == 0


def exact20_refresh_scope(
    manifest: Exact20EtfManifest,
    *,
    target_session: date,
) -> RefreshScopeSnapshot:
    policy = load_daily_refresh_policy()
    calendar = XNYSCalendarGenerator().generate(
        date.fromisoformat(manifest.warmup_start), target_session
    )
    calendar_fingerprint = sha256_hexdigest(
        {
            "calendar_key": calendar.calendar_key,
            "library": calendar.library_name,
            "library_version": calendar.library_version,
            "coverage_start": calendar.coverage_start,
            "coverage_end": calendar.coverage_end,
            "sessions": [item.session_date for item in calendar.sessions],
        }
    )
    provider = YahooDailySeriesProvider()
    subjects = tuple(
        RefreshSubject(
            subject_key=str(member.security_id),
            subject_type="security",
            provider_key=provider.provider_key,
            provider_symbol=member.symbol,
            provider_symbol_valid_from=member.listing_date,
            provider_symbol_valid_to=member.termination_date,
            cold_start=max(member.listing_date, date.fromisoformat(manifest.warmup_start)),
            required_history_sessions=manifest.required_consecutive_completed_xnys_sessions,
        )
        for member in manifest.members
    )
    return RefreshScopeSnapshot(
        dataset_key="us_etf_daily_market_exact20",
        asset_domain="etf",
        subjects=subjects,
        availability_policy_fingerprint=policy.fingerprint,
        provider_contract_fingerprint=provider.contract_fingerprint,
        cleaning_version_fingerprint=_CLEANING_VERSION,
        calendar_version_fingerprint=calendar_fingerprint,
    )


class Exact20DailyRefreshRuntime:
    """Execute one auditable exact20 logical refresh and raw-price publication."""

    def __init__(
        self,
        engine: Engine,
        *,
        artifact_root: Path,
        manifest_path: Path,
        baseline_manifest_path: Path,
        worker_key: str,
    ) -> None:
        self._engine = engine
        self._root = artifact_root.resolve()
        self._exact20 = load_exact20_etf_manifest(manifest_path)
        self._baseline_manifest_path = baseline_manifest_path.resolve()
        self._worker_key = worker_key
        self._repository = DailyRefreshRepository(engine)
        self._revision_publications = DatasetRevisionPublicationService(engine)
        self._pricing = CurrentPricingPublicationService(engine)

    def run_once(self, *, target_session: date) -> DataRefreshRunRecord:
        scope = exact20_refresh_scope(self._exact20, target_session=target_session)
        parent_manifest = self._latest_manifest(scope.dataset_key)
        parent_frame = self._parent_frame(parent_manifest)
        watermarks = _watermarks(parent_frame)
        cycle = scope.cycle(target_session)
        existing = self._latest_cycle_run(cycle.fingerprint)
        if existing is not None and existing.status.value == "completed":
            return existing
        if (
            existing is not None
            and existing.status.value == "failed"
            and not self._retry_due(cycle.fingerprint)
        ):
            return existing
        generation_ordinal = (
            existing.generation_ordinal + 1
            if existing is not None and existing.status.value == "failed"
            else existing.generation_ordinal
            if existing is not None
            else 1
        )
        refresh_mode: RefreshMode = (
            "late_revision"
            if existing is not None and existing.status.value == "failed"
            else cast(RefreshMode, existing.refresh_mode)
            if existing is not None
            else "normal"
        )
        plan = plan_incremental_refresh(
            scope,
            target_session=target_session,
            watermarks=watermarks,
            policy=load_daily_refresh_policy(),
            parent_revision_fingerprint=(
                parent_manifest.revision_fingerprint if parent_manifest else None
            ),
            generation_ordinal=generation_ordinal,
            refresh_mode=refresh_mode,
            dry_run=False,
        )
        scope_publication = self._repository.publish_scope(scope)
        run = self._repository.plan_run(plan, scope_id=scope_publication.refresh_scope_snapshot_id)
        raw_runner = DailyRawAcquisitionRunner(
            DailyRawSnapshotService(self._engine, object_root=self._root / "raw"),
            providers=DailySeriesProviderRegistry((YahooDailySeriesProvider(),)),
        )
        state: dict[str, object] = {}

        def acquire(current: DataRefreshRunRecord) -> object:
            raw = raw_runner.run(
                run_id=current.run_id,
                scope_artifact_id=scope_publication.artifact_id,
                plan=plan,
            )
            state["raw"] = raw
            return raw

        def clean(
            current: DataRefreshRunRecord, raw_value: object
        ) -> DailyCanonicalCandidate:
            raw = cast(tuple[DailyRawSnapshotPublication, ...], raw_value)
            candidate = self._clean_candidate(
                run=current,
                plan=plan,
                parent_manifest=parent_manifest,
                parent_frame=parent_frame,
                raw=raw,
            )
            state["candidate"] = candidate
            return candidate

        def quality(
            _: DataRefreshRunRecord, candidate: object
        ) -> RevisionQualityReport:
            typed = cast(DailyCanonicalCandidate, candidate)
            expected = tuple(
                item.session_date
                for item in XNYSCalendarGenerator()
                .generate(typed.manifest.coverage_start, target_session)
                .sessions
            )
            return assess_dataset_revision(
                manifest=typed.manifest,
                frame=typed.frame.reset_index(),
                expected_sessions=expected,
            )

        def gate(
            _: DataRefreshRunRecord, candidate: object, report: object
        ) -> DailyLogicalGate:
            del candidate
            logical_gate = DailyLogicalGate(cast(RevisionQualityReport, report))
            if not logical_gate.accepted:
                raise ValueError("logical Dataset revision has blocking Quality findings")
            return logical_gate

        def activate(
            current: DataRefreshRunRecord, candidate_value: object, gate_value: object
        ) -> DatasetChannelActivation:
            candidate = cast(DailyCanonicalCandidate, candidate_value)
            logical_gate = cast(DailyLogicalGate, gate_value)
            dependencies = tuple(
                DependencyInput(item.artifact_id, "daily_raw_snapshot", ordinal)
                for ordinal, item in enumerate(candidate.raw_publications)
            )
            ancestry = self._revision_ancestry_dependency(parent_manifest)
            dependencies = dependencies + ancestry
            publication = self._revision_publications.publish(
                manifest=candidate.manifest,
                quality=logical_gate.report,
                refresh_run_id=current.run_id,
                dependencies=dependencies,
            )
            consumer = self._consumer_service().publish(
                revision=publication,
                manifest=candidate.manifest,
                frame=candidate.frame,
                raw_publications=candidate.raw_publications,
                quality=logical_gate.report,
                exact20=self._exact20,
                created_by=self._worker_key,
            )
            DailyReserveRefreshService(self._engine).publish(
                target_session=cast(date, current.target_session)
            )
            Exact20ConsumerEnvironmentService(self._engine).publish(
                materialization=consumer,
                created_by=self._worker_key,
            )
            prior_id = self._latest_manifest_id(candidate.manifest.dataset_key)
            activation = self._revision_publications.activate(
                publication=publication,
                dataset_key=candidate.manifest.dataset_key,
                channel_key="logical_current",
                expected_prior_manifest_id=prior_id,
                reason="completed v0.23 daily logical refresh",
            )
            self._activate_consumer_channels(publication, consumer)
            self._publish_pricing(current, candidate)
            self._repository.record_activation(
                current.run_id,
                worker_key=self._worker_key,
                activation_id=activation.activation_id,
            )
            return activation

        def refresh_products(
            _: DataRefreshRunRecord, activation_value: object
        ) -> tuple[object, ...]:
            del activation_value
            return cast(
                tuple[object, ...],
                ProductInputRefreshService(self._engine).prepare_pending(
                    observed_at=datetime.now(UTC),
                    actor_key=self._worker_key,
                ),
            )

        return DailyRefreshOrchestrator(
            self._repository,
            worker_key=self._worker_key,
            hooks=DailyRefreshHooks(
                acquire=acquire,
                clean=clean,
                assess_quality=quality,
                publish_gate=gate,
                activate=activate,
                refresh_products=refresh_products,
            ),
        ).run(run.run_id)

    def materialize_current_consumers(self) -> Exact20ConsumerMaterialization:
        """Recover Gate/consumer projections from the current immutable head."""
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT manifest.dataset_revision_manifest_id,manifest.artifact_id,"
                    "manifest.data_refresh_run_id,manifest.manifest_document FROM "
                    "data.v023_dataset_channel_activation activation JOIN "
                    "data.v023_dataset_revision_manifest manifest ON "
                    "manifest.dataset_revision_manifest_id=activation.dataset_revision_manifest_id "
                    "WHERE activation.dataset_key='us_etf_daily_market_exact20' AND "
                    "activation.channel_key='logical_current' ORDER BY "
                    "activation.sequence_number DESC LIMIT 1"
                )
            ).mappings().one_or_none()
            if row is None:
                raise LookupError("exact20 logical-current revision was not found")
            raw_rows = connection.execute(
                text(
                    "SELECT refresh_raw_snapshot_id,artifact_id,payload_hash,storage_uri "
                    "FROM data.v023_refresh_raw_snapshot WHERE data_refresh_run_id=:run "
                    "ORDER BY subject_key"
                ),
                {"run": row["data_refresh_run_id"]},
            ).mappings().all()
        manifest_model = DatasetRevisionManifest.model_validate(row["manifest_document"])
        frame = resolve_dataset_revision(
            object_root=self._root / "revision_objects", manifest=manifest_model
        ).set_index(["asset_id", "session_date"])
        expected = tuple(
            item.session_date
            for item in XNYSCalendarGenerator()
            .generate(manifest_model.coverage_start, manifest_model.coverage_end)
            .sessions
        )
        report = assess_dataset_revision(
            manifest=manifest_model,
            frame=frame.reset_index(),
            expected_sessions=expected,
        )
        publication = DatasetRevisionPublication(
            dataset_revision_manifest_id=row["dataset_revision_manifest_id"],
            artifact_id=row["artifact_id"],
            revision_fingerprint=manifest_model.revision_fingerprint,
            reused=True,
        )
        raw = tuple(
            DailyRawSnapshotPublication(
                snapshot_id=item["refresh_raw_snapshot_id"],
                artifact_id=item["artifact_id"],
                payload_hash=str(item["payload_hash"]),
                storage_uri=str(item["storage_uri"]),
                reused=True,
            )
            for item in raw_rows
        )
        consumer = self._consumer_service().publish(
            revision=publication,
            manifest=manifest_model,
            frame=frame,
            raw_publications=raw,
            quality=report,
            exact20=self._exact20,
            created_by=self._worker_key,
        )
        Exact20ConsumerEnvironmentService(self._engine).publish(
            materialization=consumer,
            created_by=self._worker_key,
        )
        self._activate_consumer_channels(publication, consumer)
        return consumer

    def _consumer_service(self) -> Exact20ConsumerMaterializationService:
        return Exact20ConsumerMaterializationService(
            self._engine, project_root=self._root.parents[2]
        )

    def _activate_consumer_channels(
        self,
        publication: DatasetRevisionPublication,
        consumer: Exact20ConsumerMaterialization,
    ) -> None:
        for channel in (
            "research_consumable",
            "product_consumable",
            "export_consumable",
        ):
            prior = self._latest_manifest_id(
                publication_key := "us_etf_daily_market_exact20",
                channel_key=channel,
            )
            if prior == publication.dataset_revision_manifest_id:
                continue
            self._revision_publications.activate(
                publication=publication,
                dataset_key=publication_key,
                channel_key=channel,
                expected_prior_manifest_id=prior,
                reason=f"activated exact gated daily revision for {channel}",
                dataset_publication_id=consumer.dataset_publication_id,
                gate_assessment_id=consumer.gate.dataset_gate_assessment_id,
            )

    def _clean_candidate(
        self,
        *,
        run: DataRefreshRunRecord,
        plan: DailyRefreshPlan,
        parent_manifest: DatasetRevisionManifest | None,
        parent_frame: pd.DataFrame,
        raw: tuple[DailyRawSnapshotPublication, ...],
    ) -> DailyCanonicalCandidate:
        if len(raw) != len(plan.acquisition_slices):
            raise ValueError("daily raw publication count does not match the frozen plan")
        members = {str(item.security_id): item for item in self._exact20.members}
        updates: list[pd.DataFrame] = []
        sources = self._inherited_source_identities(parent_manifest, parent_frame)
        with self._engine.connect() as connection:
            rows = {
                row["refresh_raw_snapshot_id"]: row
                for row in connection.execute(
                    text(
                        "SELECT refresh_raw_snapshot_id,provider_symbol,storage_uri,as_of_at,"
                        "payload_hash FROM data.v023_refresh_raw_snapshot "
                        "WHERE data_refresh_run_id=:run"
                    ),
                    {"run": run.run_id},
                ).mappings()
            }
        for publication in raw:
            row = rows[publication.snapshot_id]
            subject = next(
                item
                for item in plan.acquisition_slices
                if item.provider_symbol == row["provider_symbol"]
            )
            member = members[subject.subject_key]
            payload = (self._root / "raw" / str(row["storage_uri"])).read_bytes()
            updates.append(
                clean_yahoo_chart_payload(
                    payload,
                    symbol=member.symbol,
                    asset_id=str(member.security_id),
                    security_id=str(member.security_id),
                    as_of_at=row["as_of_at"],
                )
            )
            asset_key = str(member.security_id)
            sources[asset_key] = tuple(
                sorted({*sources.get(asset_key, ()), str(row["payload_hash"])})
            )
        merged = merge_canonical_increment(parent_frame, tuple(updates))
        manifest = publish_dataset_revision(
            object_root=self._root / "revision_objects",
            manifest_root=self._root / "revision_manifests",
            dataset_key="us_etf_daily_market_exact20",
            asset_domain="etf",
            frame=merged,
            generation_fingerprint=run.generation_fingerprint,
            schema_fingerprint=_SCHEMA_FINGERPRINT,
            cleaning_version_fingerprint=_CLEANING_VERSION,
            source_identity_by_asset=sources,
            parent=parent_manifest,
        )
        return DailyCanonicalCandidate(
            manifest=manifest,
            frame=merged,
            raw_publications=raw,
        )

    def _publish_pricing(
        self, run: DataRefreshRunRecord, candidate: DailyCanonicalCandidate
    ) -> CurrentPricingPublication:
        target = cast(date, run.target_session)
        frame = candidate.frame.reset_index()
        available = frame.loc[frame["session_date"] <= pd.Timestamp(target)].copy()
        latest = available.sort_values("session_date").groupby("asset_id").tail(1)
        pricing_session = pd.Timestamp(latest["session_date"].min()).date()
        exact = available.loc[available["session_date"] == pd.Timestamp(pricing_session)]
        raw_artifacts = {
            item.snapshot_id: item.artifact_id for item in candidate.raw_publications
        }
        by_symbol = {item.symbol: item for item in self._exact20.members}
        with self._engine.connect() as connection:
            source_rows = tuple(
                connection.execute(
                    text(
                        "SELECT refresh_raw_snapshot_id,provider_symbol,fetched_at FROM "
                        "data.v023_refresh_raw_snapshot WHERE data_refresh_run_id=:run"
                    ),
                    {"run": run.run_id},
                ).mappings()
            )
        source_by_security = {
            str(by_symbol[str(row["provider_symbol"])].security_id): row
            for row in source_rows
        }
        observations = tuple(
            CurrentPriceObservation(
                security_id=uuid.UUID(str(row.asset_id)),
                provider_symbol=by_symbol[
                    next(
                        item.symbol
                        for item in self._exact20.members
                        if str(item.security_id) == str(row.asset_id)
                    )
                ].symbol,
                raw_close=float(row.close_raw),
                pricing_session=pricing_session,
                raw_snapshot_artifact_id=raw_artifacts[
                    source_by_security[str(row.asset_id)]["refresh_raw_snapshot_id"]
                ],
            )
            for row in exact.itertuples(index=False)
        )
        if len(observations) != len(self._exact20.members):
            raise ValueError("current pricing snapshot does not cover the exact20 scope")
        fetched_at = max(cast(datetime, row["fetched_at"]) for row in source_rows)
        fresh = pricing_session == target
        snapshot = CurrentPricingSnapshot(
            dataset_key=candidate.manifest.dataset_key,
            pricing_session=pricing_session,
            fetched_at=fetched_at,
            provider_key="yahoo_yfinance",
            freshness_status="fresh" if fresh else "stale",
            freshness_reason=(
                "target_session_complete"
                if fresh
                else f"latest_common_session_precedes_target:{target.isoformat()}"
            ),
            observations=observations,
        )
        return self._pricing.publish(snapshot, refresh_run_id=run.run_id)

    def _latest_manifest(self, dataset_key: str) -> DatasetRevisionManifest | None:
        path = self._root / "revision_manifests"
        with self._engine.connect() as connection:
            document = connection.scalar(
                text(
                    "SELECT manifest.manifest_document FROM "
                    "data.v023_dataset_channel_activation activation JOIN "
                    "data.v023_dataset_revision_manifest manifest ON "
                    "manifest.dataset_revision_manifest_id="
                    "activation.dataset_revision_manifest_id WHERE "
                    "activation.dataset_key=:dataset AND "
                    "activation.channel_key='logical_current' ORDER BY "
                    "activation.sequence_number DESC LIMIT 1"
                ),
                {"dataset": dataset_key},
            )
        if document is None:
            return None
        fingerprint = DatasetRevisionManifest.model_validate(document).revision_fingerprint
        return load_dataset_revision_manifest(path / f"{fingerprint}.json")

    def _revision_ancestry_dependency(
        self, parent: DatasetRevisionManifest | None
    ) -> tuple[DependencyInput, ...]:
        with self._engine.connect() as connection:
            if parent is not None:
                artifact_id = connection.scalar(
                    text(
                        "SELECT artifact_id FROM data.v023_dataset_revision_manifest "
                        "WHERE revision_fingerprint=:fingerprint"
                    ),
                    {"fingerprint": parent.revision_fingerprint},
                )
                if artifact_id is None:
                    raise LookupError("parent logical revision Artifact was not found")
                return (DependencyInput(artifact_id, "parent_dataset_revision", 0),)
            artifact_id = connection.scalar(
                text(
                    "SELECT artifact_id FROM data.dataset_publication WHERE "
                    "dataset_key='us_etf_daily_market_exact20' ORDER BY version_number ASC "
                    "LIMIT 1"
                )
            )
        if artifact_id is None:
            raise LookupError("bootstrap exact20 Dataset Artifact was not found")
        return (DependencyInput(artifact_id, "bootstrap_canonical_dataset", 0),)

    def _inherited_source_identities(
        self,
        parent: DatasetRevisionManifest | None,
        parent_frame: pd.DataFrame,
    ) -> dict[str, tuple[str, ...]]:
        asset_ids = tuple(
            sorted(str(item) for item in parent_frame.index.get_level_values("asset_id").unique())
        )
        if parent is None:
            fingerprint = hashlib.sha256(self._baseline_manifest_path.read_bytes()).hexdigest()
            return {asset_id: (fingerprint,) for asset_id in asset_ids}
        inherited: dict[str, set[str]] = {asset_id: set() for asset_id in asset_ids}
        for partition in parent.partitions:
            for asset_id in partition.asset_ids:
                inherited.setdefault(asset_id, set()).update(
                    partition.source_identity_fingerprints
                )
        return {
            asset_id: tuple(sorted(fingerprints))
            for asset_id, fingerprints in inherited.items()
        }

    def _latest_cycle_run(self, cycle_fingerprint: str) -> DataRefreshRunRecord | None:
        with self._engine.connect() as connection:
            run_id = connection.scalar(
                text(
                    "SELECT data_refresh_run_id FROM ops.v023_data_refresh_run "
                    "WHERE cycle_fingerprint=:cycle ORDER BY generation_ordinal DESC LIMIT 1"
                ),
                {"cycle": cycle_fingerprint},
            )
        return self._repository.get(run_id) if isinstance(run_id, uuid.UUID) else None

    def _retry_due(self, cycle_fingerprint: str) -> bool:
        """Back off repeated failures without creating another immutable generation."""
        with self._engine.connect() as connection:
            due = connection.scalar(
                text(
                    "SELECT requested_at + make_interval(secs=>LEAST(21600,"
                    "900*power(2,generation_ordinal-1)))<=now() FROM "
                    "ops.v023_data_refresh_run WHERE cycle_fingerprint=:cycle "
                    "ORDER BY generation_ordinal DESC LIMIT 1"
                ),
                {"cycle": cycle_fingerprint},
            )
        return due is True

    def _latest_manifest_id(
        self, dataset_key: str, *, channel_key: str = "logical_current"
    ) -> uuid.UUID | None:
        with self._engine.connect() as connection:
            return cast(
                uuid.UUID | None,
                connection.scalar(
                    text(
                        "SELECT dataset_revision_manifest_id FROM "
                        "data.v023_dataset_channel_activation WHERE dataset_key=:dataset "
                        "AND channel_key=:channel ORDER BY sequence_number DESC LIMIT 1"
                    ),
                    {"dataset": dataset_key, "channel": channel_key},
                ),
            )

    def _parent_frame(
        self, manifest: DatasetRevisionManifest | None
    ) -> pd.DataFrame:
        if manifest is not None:
            resolved = resolve_dataset_revision(
                object_root=self._root / "revision_objects", manifest=manifest
            )
            return resolved.set_index(["asset_id", "session_date"])
        return _load_exact20_baseline(self._baseline_manifest_path)


def _watermarks(frame: pd.DataFrame) -> dict[str, date]:
    result: dict[str, date] = {}
    for asset_id, rows in frame.groupby(level="asset_id"):
        result[str(asset_id)] = pd.Timestamp(
            rows.index.get_level_values("session_date").max()
        ).date()
    return result


def _load_exact20_baseline(manifest_path: Path) -> pd.DataFrame:
    document = json.loads(manifest_path.read_text(encoding="utf-8"))
    root = manifest_path.parent
    rows: list[dict[str, object]] = []
    for partition in document["partitions"]:
        path = root / partition["path"]
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            for line in stream:
                item = json.loads(line)
                provider = item["provider_split_normalized_ohlcv"]
                distributions = item["cash_distributions"]
                rows.append(
                    {
                        "asset_id": item["security_id"],
                        "session_date": item["session_date"],
                        "open_provider_split_adj": provider["open"],
                        "high_provider_split_adj": provider["high"],
                        "low_provider_split_adj": provider["low"],
                        "close_provider_split_adj": provider["close"],
                        "close_raw": item["raw_as_traded_ohlcv"]["close"],
                        "provider_adj_close_evidence": item["provider_adj_close"],
                        "volume_raw": provider["volume"],
                        "dividend_raw": distributions["dividend"],
                        "capital_gain_raw": distributions["capital_gain"],
                        "split_ratio_raw": item["split_event"]["ratio"],
                        "source_row_fingerprint": item["row_fingerprint"],
                    }
                )
    frame = pd.DataFrame(rows)
    frame["session_date"] = pd.to_datetime(frame["session_date"])
    numeric = [
        column
        for column in frame.columns
        if column not in {"asset_id", "session_date", "source_row_fingerprint"}
    ]
    frame[numeric] = frame[numeric].apply(pd.to_numeric, errors="coerce")
    return rebuild_total_return_adjustment(
        frame.set_index(["asset_id", "session_date"]).sort_index()
    )
