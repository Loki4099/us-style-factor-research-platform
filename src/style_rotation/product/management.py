"""Durable Product catalogue, lifecycle, evidence and recommendation reads."""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal, cast

import numpy as np
import pandas as pd
from sqlalchemy import Engine, delete, insert, inspect, select, update
from sqlalchemy.engine import Connection

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.persistence.v024_schema import V024_METADATA
from style_rotation.product.persistence import ProductDefinitionSeed

_DEFINITION = V024_METADATA.tables["product.product_definition"]
_VERSION = V024_METADATA.tables["product.product_version"]
_EVIDENCE = V024_METADATA.tables["product.research_evidence"]
_PARTITION = V024_METADATA.tables["product.research_evidence_partition"]
_DEPLOYMENT = V024_METADATA.tables["product.deployment"]
_MODEL_STATE = V024_METADATA.tables["product.model_state"]
_RECOMMENDATION = V024_METADATA.tables["product.recommendation"]
_MEMBER = V024_METADATA.tables["product.recommendation_member"]
_HEAD = V024_METADATA.tables["product.recommendation_head"]
_RUN = V024_METADATA.tables["ops.product_run"]
_SECURITY = V024_METADATA.tables["catalog.security"]

LifecycleState = Literal["not_activated", "active", "suspended", "invalidated"]
RecommendationState = Literal["current", "degraded", "unavailable"]


class ProductManagementError(ValueError):
    """A Product management command or persisted Product is invalid."""


@dataclass(frozen=True, slots=True)
class ProductVersionSnapshot:
    product_version_id: uuid.UUID
    version_number: int
    semantic_fingerprint: str
    decision_schedule_key: str
    production_activation_channel: str
    market_execution_environment_key: str
    model_keys: tuple[str, ...]
    strategy_keys: tuple[str, ...]
    warning_codes: tuple[str, ...]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ProductEvidenceSnapshot:
    product_research_evidence_id: uuid.UUID
    source_experiment_identity: str
    source_plan_fingerprint: str
    benchmark_subject_security_key: str
    benchmark_dataset_revision_id: uuid.UUID
    coverage_start: date
    coverage_end: date
    manifest_hash: str
    warning_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProductRecommendationMemberSnapshot:
    member_role: str
    member_key: str
    security_sid: uuid.UUID | None
    security_key: str | None
    symbol: str | None
    name: str | None
    rank: int | None
    score: float | None
    selected: bool
    retained_by_buffer: bool
    target_weight: float
    missing_reason: str | None


@dataclass(frozen=True, slots=True)
class ProductRecommendationSnapshot:
    product_recommendation_id: uuid.UUID
    product_version_id: uuid.UUID
    decision_session: date
    decision_cutoff_at: datetime
    effective_session: date
    data_known_at: datetime
    published_at: datetime
    asset_pool_revision_id: uuid.UUID
    quality_gate_id: uuid.UUID
    schedule_id: uuid.UUID
    signal_transformation_fingerprint: str
    product_model_state_id: uuid.UUID | None
    strategy_identity: str
    warning_codes: tuple[str, ...]
    members: tuple[ProductRecommendationMemberSnapshot, ...]


@dataclass(frozen=True, slots=True)
class ProductRunSnapshot:
    product_run_id: uuid.UUID
    product_version_id: uuid.UUID
    decision_session: date
    status: str
    requested_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    asset_pool_revision_id: uuid.UUID | None
    product_recommendation_id: uuid.UUID | None
    attempt_count: int
    failure_code: str | None
    warning_codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProductBacktestPoint:
    session_date: date
    gross_nav: float
    net_nav: float
    benchmark_nav: float
    drawdown: float


@dataclass(frozen=True, slots=True)
class ProductBacktestSnapshot:
    cost_profile_key: str
    coverage_start: date
    coverage_end: date
    total_point_count: int
    metrics: tuple[dict[str, object], ...]
    windows: tuple[dict[str, object], ...]
    series: tuple[ProductBacktestPoint, ...]


@dataclass(frozen=True, slots=True)
class ProductMethodSnapshot:
    factors: tuple[dict[str, object], ...]
    signals: tuple[dict[str, object], ...]
    model: dict[str, object]
    strategy: dict[str, object]
    defense: dict[str, object] | None


@dataclass(frozen=True, slots=True)
class ProductSummary:
    product_definition_id: uuid.UUID
    product_key: str
    display_name: str
    description: str | None
    lifecycle_state: LifecycleState
    deployment_generation: int
    active_product_version_id: uuid.UUID | None
    latest_version_number: int
    decision_schedule_key: str
    production_activation_channel: str
    recommendation_state: RecommendationState
    recommendation_decision_session: date | None
    recommendation_effective_session: date | None
    warning_codes: tuple[str, ...]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ProductDetail:
    summary: ProductSummary
    versions: tuple[ProductVersionSnapshot, ...]
    selected_version_id: uuid.UUID
    evidence: ProductEvidenceSnapshot
    method: ProductMethodSnapshot
    backtests: tuple[ProductBacktestSnapshot, ...]
    current_recommendation: ProductRecommendationSnapshot | None
    recommendation_history: tuple[ProductRecommendationSnapshot, ...]
    runs: tuple[ProductRunSnapshot, ...]


@dataclass(frozen=True, slots=True)
class ProductLifecycleResult:
    product_key: str
    product_version_id: uuid.UUID
    lifecycle_state: Literal["active", "suspended"]
    generation: int
    warning_codes: tuple[str, ...]


class ProductManagementService:
    """Own the Product catalogue and its user-controlled lifecycle."""

    def __init__(self, engine: Engine, *, product_root: Path) -> None:
        self._engine = engine
        self._product_root = product_root.resolve()

    def list(self) -> tuple[ProductSummary, ...]:
        with self._engine.connect() as connection:
            keys = tuple(
                connection.execute(
                    select(_DEFINITION.c.product_key).order_by(_DEFINITION.c.product_key)
                ).scalars()
            )
        return tuple(self._summary(key) for key in keys)

    def get(
        self,
        product_key: str,
        *,
        product_version_id: uuid.UUID | None = None,
        max_points: int = 600,
    ) -> ProductDetail:
        if max_points < 2 or max_points > 2_000:
            raise ProductManagementError("product_backtest_point_limit_is_invalid")
        with self._engine.connect() as connection:
            definition = (
                connection.execute(
                    select(_DEFINITION).where(_DEFINITION.c.product_key == product_key)
                )
                .mappings()
                .one_or_none()
            )
            if definition is None:
                raise ProductManagementError("product_not_found")
            version_rows = tuple(
                connection.execute(
                    select(_VERSION)
                    .where(_VERSION.c.product_definition_id == definition["product_definition_id"])
                    .order_by(_VERSION.c.version_number.desc())
                ).mappings()
            )
            if not version_rows:
                raise ProductManagementError("product_has_no_version")
            deployment = (
                connection.execute(
                    select(_DEPLOYMENT).where(
                        _DEPLOYMENT.c.product_definition_id == definition["product_definition_id"]
                    )
                )
                .mappings()
                .one_or_none()
            )
            selected_id = product_version_id or (
                cast(uuid.UUID, deployment["deployed_product_version_id"])
                if deployment is not None
                else cast(uuid.UUID, version_rows[0]["product_version_id"])
            )
            selected = next(
                (row for row in version_rows if row["product_version_id"] == selected_id),
                None,
            )
            if selected is None:
                raise ProductManagementError("product_version_not_found")
            evidence = (
                connection.execute(
                    select(_EVIDENCE).where(_EVIDENCE.c.product_version_id == selected_id)
                )
                .mappings()
                .one_or_none()
            )
            if evidence is None:
                raise ProductManagementError("product_version_evidence_is_absent")
            partition_rows = tuple(
                connection.execute(
                    select(_PARTITION)
                    .where(
                        _PARTITION.c.product_research_evidence_id
                        == evidence["product_research_evidence_id"]
                    )
                    .order_by(_PARTITION.c.cost_profile_key)
                ).mappings()
            )
            recommendations = self._recommendations(
                connection,
                version_ids=tuple(
                    cast(uuid.UUID, row["product_version_id"]) for row in version_rows
                ),
                limit=24,
            )
            head = (
                connection.execute(select(_HEAD).where(_HEAD.c.product_version_id == selected_id))
                .mappings()
                .one_or_none()
            )
            current_recommendation = next(
                (
                    item
                    for item in recommendations
                    if head is not None
                    and item.product_recommendation_id == head["product_recommendation_id"]
                ),
                None,
            )
            run_rows = tuple(
                connection.execute(
                    select(_RUN)
                    .where(
                        _RUN.c.product_version_id.in_(
                            tuple(row["product_version_id"] for row in version_rows)
                        )
                    )
                    .order_by(_RUN.c.decision_session.desc(), _RUN.c.requested_at.desc())
                    .limit(24)
                ).mappings()
            )
        versions = tuple(
            _version_snapshot(row, evidence_warning_codes=self._version_warnings(row))
            for row in version_rows
        )
        backtests = _read_backtests(
            self._product_root,
            evidence=evidence,
            partitions=partition_rows,
            max_points=max_points,
        )
        return ProductDetail(
            summary=self._summary(product_key),
            versions=versions,
            selected_version_id=selected_id,
            evidence=_evidence_snapshot(evidence),
            method=_method_snapshot(cast(dict[str, object], selected["resolved_configuration"])),
            backtests=backtests,
            current_recommendation=current_recommendation,
            recommendation_history=recommendations,
            runs=tuple(_run_snapshot(row) for row in run_rows),
        )

    def update_metadata(
        self,
        product_key: str,
        definition: ProductDefinitionSeed,
    ) -> ProductSummary:
        if definition.product_key != product_key:
            raise ProductManagementError("product_key_is_immutable")
        with self._engine.begin() as connection:
            changed = connection.execute(
                update(_DEFINITION)
                .where(_DEFINITION.c.product_key == product_key)
                .values(
                    display_name=definition.display_name.strip(),
                    description=definition.description,
                    updated_at=datetime.now(UTC),
                )
            )
            if changed.rowcount != 1:
                raise ProductManagementError("product_not_found")
        return self._summary(product_key)

    def activate(
        self,
        product_key: str,
        *,
        product_version_id: uuid.UUID,
        expected_generation: int,
    ) -> ProductLifecycleResult:
        if expected_generation < 0:
            raise ProductManagementError("product_deployment_generation_is_invalid")
        from style_rotation.product.validity import record_invalidations, require_valid_product

        record_invalidations(self._engine)
        require_valid_product(self._engine, product_version_id)
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            definition = (
                connection.execute(
                    select(_DEFINITION).where(_DEFINITION.c.product_key == product_key)
                )
                .mappings()
                .one_or_none()
            )
            if definition is None:
                raise ProductManagementError("product_not_found")
            version = (
                connection.execute(
                    select(_VERSION).where(
                        _VERSION.c.product_version_id == product_version_id,
                        _VERSION.c.product_definition_id == definition["product_definition_id"],
                    )
                )
                .mappings()
                .one_or_none()
            )
            if version is None:
                raise ProductManagementError("product_version_not_found")
            from style_rotation.config.runtime_release import runtime_contract_release

            if (
                runtime_contract_release().manifest.contract_version == "0.25.0"
                and "framework_selection" not in version["resolved_configuration"]
            ):
                raise ProductManagementError("historical_product_requires_framework_redeployment")
            promotion = version["resolved_configuration"].get("rotation_promotion", {})
            if promotion.get("deployment_grade") == "RESEARCH_ONLY":
                raise ProductManagementError("product_research_only_cannot_activate")
            evidence = (
                connection.execute(
                    select(_EVIDENCE).where(_EVIDENCE.c.product_version_id == product_version_id)
                )
                .mappings()
                .one()
            )
            current = (
                connection.execute(
                    select(_DEPLOYMENT)
                    .where(
                        _DEPLOYMENT.c.product_definition_id == definition["product_definition_id"]
                    )
                    .with_for_update()
                )
                .mappings()
                .one_or_none()
            )
            generation = 1 if current is None else int(current["generation"]) + 1
            observed = 0 if current is None else int(current["generation"])
            if observed != expected_generation:
                raise ProductManagementError("product_deployment_generation_conflict")
            warnings = _canonical_strings(evidence["warning_codes"])
            values = {
                "deployed_product_version_id": product_version_id,
                "lifecycle_state": "active",
                "generation": generation,
                "warning_codes": list(warnings),
                "activated_at": now,
                "updated_at": now,
            }
            if current is None:
                connection.execute(
                    insert(_DEPLOYMENT).values(
                        product_definition_id=definition["product_definition_id"],
                        **values,
                    )
                )
            else:
                connection.execute(
                    update(_DEPLOYMENT)
                    .where(
                        _DEPLOYMENT.c.product_definition_id == definition["product_definition_id"]
                    )
                    .values(**values)
                )
        return ProductLifecycleResult(
            product_key=product_key,
            product_version_id=product_version_id,
            lifecycle_state="active",
            generation=generation,
            warning_codes=warnings,
        )

    def suspend(
        self,
        product_key: str,
        *,
        expected_generation: int,
    ) -> ProductLifecycleResult:
        now = datetime.now(UTC)
        with self._engine.begin() as connection:
            row = (
                connection.execute(
                    select(_DEPLOYMENT, _DEFINITION.c.product_key)
                    .join(
                        _DEFINITION,
                        _DEFINITION.c.product_definition_id == _DEPLOYMENT.c.product_definition_id,
                    )
                    .where(_DEFINITION.c.product_key == product_key)
                    .with_for_update()
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise ProductManagementError("product_is_not_activated")
            if int(row["generation"]) != expected_generation:
                raise ProductManagementError("product_deployment_generation_conflict")
            generation = expected_generation + 1
            connection.execute(
                update(_DEPLOYMENT)
                .where(_DEPLOYMENT.c.product_definition_id == row["product_definition_id"])
                .values(
                    lifecycle_state="suspended",
                    generation=generation,
                    updated_at=now,
                )
            )
        return ProductLifecycleResult(
            product_key=product_key,
            product_version_id=row["deployed_product_version_id"],
            lifecycle_state="suspended",
            generation=generation,
            warning_codes=_canonical_strings(row["warning_codes"]),
        )

    def retire(self, product_key: str, *, confirmation: str) -> None:
        if confirmation != product_key:
            raise ProductManagementError("product_retirement_confirmation_differs")
        target = (self._product_root / product_key).resolve()
        if not target.is_relative_to(self._product_root):
            raise ProductManagementError("product_retirement_path_escapes_root")
        self._product_root.mkdir(parents=True, exist_ok=True)
        for orphan in _retirement_tombstones(self._product_root, product_key):
            _remove_product_tree(orphan)
        with self._engine.connect() as connection:
            definition_id = connection.scalar(
                select(_DEFINITION.c.product_definition_id).where(
                    _DEFINITION.c.product_key == product_key
                )
            )
        if definition_id is None:
            if target.exists():
                _remove_product_tree(target)
            return
        tombstone: Path | None = None
        if target.exists():
            tombstone = Path(
                tempfile.mkdtemp(prefix=f".retiring-{product_key}-", dir=self._product_root)
            )
            tombstone.rmdir()
            target.replace(tombstone)
        try:
            with self._engine.begin() as connection:
                versions = tuple(
                    connection.scalars(
                        select(_VERSION.c.product_version_id).where(
                            _VERSION.c.product_definition_id == definition_id
                        )
                    )
                )
                version_keys = {str(v) for v in versions}
                for row in connection.execute(select(_VERSION)).mappings():
                    if row["product_definition_id"] == definition_id:
                        continue
                    timing = row["resolved_configuration"].get("market_timing", {})
                    if timing.get("parent_product_version_id") in version_keys:
                        raise ProductManagementError(
                            "product_retirement_requires_dependent_products_first"
                        )
                from style_rotation.product.timing import TIMING_METADATA

                for name in ("timing_daily_state", "timing_configuration"):
                    table = TIMING_METADATA.tables[f"product.{name}"]
                    if inspect(connection).has_table(name, schema="product"):
                        connection.execute(
                            delete(table).where(table.c.product_version_id.in_(version_keys))
                        )
                removed = connection.execute(
                    delete(_DEFINITION).where(_DEFINITION.c.product_definition_id == definition_id)
                )
                if removed.rowcount != 1:
                    raise ProductManagementError("product_not_found")
        except BaseException:
            if tombstone is not None and tombstone.exists() and not target.exists():
                tombstone.replace(target)
            raise
        if tombstone is not None and tombstone.exists():
            _remove_product_tree(tombstone)

    def _summary(self, product_key: str) -> ProductSummary:
        with self._engine.connect() as connection:
            definition = (
                connection.execute(
                    select(_DEFINITION).where(_DEFINITION.c.product_key == product_key)
                )
                .mappings()
                .one_or_none()
            )
            if definition is None:
                raise ProductManagementError("product_not_found")
            versions = tuple(
                connection.execute(
                    select(_VERSION)
                    .where(_VERSION.c.product_definition_id == definition["product_definition_id"])
                    .order_by(_VERSION.c.version_number.desc())
                ).mappings()
            )
            if not versions:
                raise ProductManagementError("product_has_no_version")
            deployment = (
                connection.execute(
                    select(_DEPLOYMENT).where(
                        _DEPLOYMENT.c.product_definition_id == definition["product_definition_id"]
                    )
                )
                .mappings()
                .one_or_none()
            )
            selected = (
                next(
                    row
                    for row in versions
                    if deployment is not None
                    and row["product_version_id"] == deployment["deployed_product_version_id"]
                )
                if deployment is not None
                else versions[0]
            )
            head = (
                connection.execute(
                    select(_HEAD, _RECOMMENDATION)
                    .join(
                        _RECOMMENDATION,
                        _RECOMMENDATION.c.product_recommendation_id
                        == _HEAD.c.product_recommendation_id,
                    )
                    .where(_HEAD.c.product_version_id == selected["product_version_id"])
                )
                .mappings()
                .one_or_none()
            )
            unresolved_failure = head is not None and _has_newer_failure(
                connection,
                product_version_id=selected["product_version_id"],
                decision_session=head["decision_session"],
                published_at=head["published_at"],
            )
            evidence = connection.execute(
                select(_EVIDENCE.c.warning_codes).where(
                    _EVIDENCE.c.product_version_id == selected["product_version_id"]
                )
            ).scalar_one()
        lifecycle: LifecycleState = cast(
            LifecycleState,
            "not_activated" if deployment is None else deployment["lifecycle_state"],
        )
        from style_rotation.product.validity import invalidation_reasons

        invalid = invalidation_reasons(self._engine, selected["product_version_id"])
        if invalid:
            lifecycle = "invalidated"
            evidence = tuple(evidence) + invalid
        if head is None:
            recommendation_state: RecommendationState = "unavailable"
        elif unresolved_failure or invalid:
            recommendation_state = "degraded"
        else:
            recommendation_state = "current"
        summary = ProductSummary(
            product_definition_id=definition["product_definition_id"],
            product_key=product_key,
            display_name=definition["display_name"],
            description=definition["description"],
            lifecycle_state=lifecycle,
            deployment_generation=(0 if deployment is None else int(deployment["generation"])),
            active_product_version_id=(
                None if deployment is None else deployment["deployed_product_version_id"]
            ),
            latest_version_number=int(versions[0]["version_number"]),
            decision_schedule_key=selected["decision_schedule_key"],
            production_activation_channel=selected["production_activation_channel"],
            recommendation_state=recommendation_state,
            recommendation_decision_session=(None if head is None else head["decision_session"]),
            recommendation_effective_session=(None if head is None else head["effective_session"]),
            warning_codes=_canonical_strings(evidence),
            created_at=definition["created_at"],
            updated_at=definition["updated_at"],
        )

        if "market_timing" in selected["resolved_configuration"]:
            from style_rotation.product.timing import ProductTimingStore

            timing = ProductTimingStore(self._engine).read(selected["product_version_id"])
            if timing is not None:
                summary = replace(
                    summary,
                    recommendation_state="current",
                    recommendation_decision_session=timing.decision_session,
                    recommendation_effective_session=timing.effective_session,
                )
        return summary

    def _version_warnings(self, row: object) -> tuple[str, ...]:
        mapping = cast(dict[str, object], row)
        with self._engine.connect() as connection:
            value = connection.scalar(
                select(_EVIDENCE.c.warning_codes).where(
                    _EVIDENCE.c.product_version_id == mapping["product_version_id"]
                )
            )
        return _canonical_strings(value)

    @staticmethod
    def _recommendations(
        connection: Connection,
        *,
        version_ids: tuple[uuid.UUID, ...],
        limit: int,
    ) -> tuple[ProductRecommendationSnapshot, ...]:
        rows = tuple(
            connection.execute(
                select(_RECOMMENDATION)
                .where(_RECOMMENDATION.c.product_version_id.in_(version_ids))
                .order_by(
                    _RECOMMENDATION.c.decision_session.desc(),
                    _RECOMMENDATION.c.published_at.desc(),
                )
                .limit(limit)
            ).mappings()
        )
        result: list[ProductRecommendationSnapshot] = []
        for row in rows:
            member_rows = tuple(
                connection.execute(
                    select(
                        _MEMBER,
                        _SECURITY.c.security_key,
                        _SECURITY.c.name,
                    )
                    .outerjoin(
                        _SECURITY,
                        _SECURITY.c.security_sid == _MEMBER.c.security_sid,
                    )
                    .where(_MEMBER.c.product_recommendation_id == row["product_recommendation_id"])
                    .order_by(_MEMBER.c.member_role, _MEMBER.c.member_key)
                ).mappings()
            )
            symbols = _dated_symbols(connection, member_rows, row["decision_session"])
            result.append(
                ProductRecommendationSnapshot(
                    product_recommendation_id=row["product_recommendation_id"],
                    product_version_id=row["product_version_id"],
                    decision_session=row["decision_session"],
                    decision_cutoff_at=row["decision_cutoff_at"],
                    effective_session=row["effective_session"],
                    data_known_at=row["data_known_at"],
                    published_at=row["published_at"],
                    asset_pool_revision_id=row["asset_pool_revision_id"],
                    quality_gate_id=row["quality_gate_id"],
                    schedule_id=row["schedule_id"],
                    signal_transformation_fingerprint=row["signal_transformation_fingerprint"],
                    product_model_state_id=row["product_model_state_id"],
                    strategy_identity=row["strategy_identity"],
                    warning_codes=_canonical_strings(row["warning_codes"]),
                    members=tuple(
                        _member_snapshot(
                            {**item, "display_symbol": symbols.get(item["security_sid"])}
                        )
                        for item in member_rows
                    ),
                )
            )
        return tuple(result)


def _version_snapshot(
    row: object,
    *,
    evidence_warning_codes: tuple[str, ...],
) -> ProductVersionSnapshot:
    value = cast(dict[str, object], row)
    return ProductVersionSnapshot(
        product_version_id=cast(uuid.UUID, value["product_version_id"]),
        version_number=int(cast(int, value["version_number"])),
        semantic_fingerprint=str(value["semantic_fingerprint"]),
        decision_schedule_key=str(value["decision_schedule_key"]),
        production_activation_channel=str(value["production_activation_channel"]),
        market_execution_environment_key=str(value["market_execution_environment_key"]),
        model_keys=_canonical_strings(value["model_family_and_preset_keys"]),
        strategy_keys=_canonical_strings(value["strategy_and_defense_preset_keys"]),
        warning_codes=evidence_warning_codes,
        created_at=cast(datetime, value["created_at"]),
    )


def _evidence_snapshot(row: object) -> ProductEvidenceSnapshot:
    value = cast(dict[str, object], row)
    return ProductEvidenceSnapshot(
        product_research_evidence_id=cast(uuid.UUID, value["product_research_evidence_id"]),
        source_experiment_identity=str(value["source_experiment_identity"]),
        source_plan_fingerprint=str(value["source_plan_fingerprint"]),
        benchmark_subject_security_key=str(value["benchmark_subject_security_key"]),
        benchmark_dataset_revision_id=cast(uuid.UUID, value["benchmark_dataset_revision_id"]),
        coverage_start=cast(date, value["coverage_start"]),
        coverage_end=cast(date, value["coverage_end"]),
        manifest_hash=str(value["manifest_hash"]),
        warning_codes=_canonical_strings(value["warning_codes"]),
    )


def _member_snapshot(row: object) -> ProductRecommendationMemberSnapshot:
    value = cast(dict[str, object], row)
    score = value["score"]
    security_key = cast(str | None, value["security_key"])
    return ProductRecommendationMemberSnapshot(
        member_role=str(value["member_role"]),
        member_key=str(value["member_key"]),
        security_sid=cast(uuid.UUID | None, value["security_sid"]),
        security_key=security_key,
        symbol=value.get("display_symbol")
        or (None if security_key is None else security_key.removeprefix("v024:").upper()),
        name=cast(str | None, value["name"]),
        rank=cast(int | None, value["rank"]),
        score=None if score is None else float(cast(float, score)),
        selected=bool(value["selected"]),
        retained_by_buffer=bool(value["retained_by_buffer"]),
        target_weight=float(cast(float, value["target_weight"])),
        missing_reason=cast(str | None, value["missing_reason"]),
    )


def _run_snapshot(row: object) -> ProductRunSnapshot:
    value = cast(dict[str, object], row)
    return ProductRunSnapshot(
        product_run_id=cast(uuid.UUID, value["product_run_id"]),
        product_version_id=cast(uuid.UUID, value["product_version_id"]),
        decision_session=cast(date, value["decision_session"]),
        status=str(value["status"]),
        requested_at=cast(datetime, value["requested_at"]),
        started_at=cast(datetime | None, value["started_at"]),
        finished_at=cast(datetime | None, value["finished_at"]),
        asset_pool_revision_id=cast(uuid.UUID | None, value["asset_pool_revision_id"]),
        product_recommendation_id=cast(uuid.UUID | None, value["product_recommendation_id"]),
        attempt_count=int(cast(int, value["attempt_count"])),
        failure_code=cast(str | None, value["failure_code"]),
        warning_codes=_canonical_strings(value["warning_codes"]),
    )


def _read_backtests(
    root: Path,
    *,
    evidence: object,
    partitions: tuple[object, ...],
    max_points: int,
) -> tuple[ProductBacktestSnapshot, ...]:
    evidence_row = cast(dict[str, object], evidence)
    metrics_document = cast(dict[str, object], evidence_row["metrics_document"])
    windows_document = cast(dict[str, object], evidence_row["evaluation_windows"])
    results: list[ProductBacktestSnapshot] = []
    for raw in partitions:
        row = cast(dict[str, object], raw)
        path = (root / str(row["object_uri"])).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ProductManagementError("product_evidence_partition_is_absent")
        if _file_sha256(path) != row["payload_hash"]:
            raise ProductManagementError("product_evidence_partition_hash_differs")
        frame = pd.read_parquet(path)
        required = {"session_date", "gross_nav", "net_nav", "benchmark_nav"}
        if not required.issubset(frame.columns) or len(frame) != int(cast(int, row["row_count"])):
            raise ProductManagementError("product_evidence_partition_schema_differs")
        frame = frame.sort_values("session_date", kind="mergesort").reset_index(drop=True)
        net = pd.to_numeric(frame["net_nav"], errors="raise").to_numpy(dtype=float)
        drawdown = net / np.maximum.accumulate(net) - 1.0
        indices = _downsample_indices(len(frame), max_points=max_points)
        series = tuple(
            ProductBacktestPoint(
                session_date=pd.Timestamp(frame.iloc[index]["session_date"]).date(),
                gross_nav=float(frame.iloc[index]["gross_nav"]),
                net_nav=float(frame.iloc[index]["net_nav"]),
                benchmark_nav=float(frame.iloc[index]["benchmark_nav"]),
                drawdown=float(drawdown[index]),
            )
            for index in indices
        )
        cost = str(row["cost_profile_key"])
        metric_value = cast(dict[str, object], metrics_document.get(cost, {}))
        metrics = metric_value.get("rows", ())
        windows = windows_document.get(cost, ())
        results.append(
            ProductBacktestSnapshot(
                cost_profile_key=cost,
                coverage_start=cast(date, row["coverage_start"]),
                coverage_end=cast(date, row["coverage_end"]),
                total_point_count=len(frame),
                metrics=tuple(cast(list[dict[str, object]], metrics)),
                windows=tuple(cast(list[dict[str, object]], windows)),
                series=series,
            )
        )
    if {item.cost_profile_key for item in results} != {
        "standard_10bps_per_side",
        "stress_20bps_per_side",
    }:
        raise ProductManagementError("product_evidence_cost_profiles_are_incomplete")
    return tuple(sorted(results, key=lambda item: item.cost_profile_key))


def _method_snapshot(configuration: dict[str, object]) -> ProductMethodSnapshot:
    methods = current_research_method_registry()
    factor_registry = load_factor_registry()
    factor_ids = _canonical_strings(configuration.get("factor_definition_ids"))
    factors_by_id = {item.definition_id: item for item in factor_registry.definitions}
    factors = tuple(
        {
            "definition_id": item.definition_id,
            "display_name": item.display_name,
            "family_key": item.family_key,
            "direction": item.direction,
            "source_formula": item.source_formula,
            "required_history_sessions": item.history.required_history_sessions,
        }
        for key in factor_ids
        if (item := factors_by_id.get(key)) is not None
    )
    framework = configuration.get("framework_selection")
    if isinstance(framework, dict):
        branches = cast(list[dict[str, object]], framework["branches"])
        return ProductMethodSnapshot(
            factors=factors,
            signals=tuple(cast(dict[str, object], b["signals"]) for b in branches),
            model={
                "name": " / ".join(
                    str(
                        cast(dict[str, Any], cast(dict[str, Any], b["signals"])["model"])[
                            "family_key"
                        ]
                    )
                    for b in branches
                ),
                "branches": branches,
            },
            strategy={
                "name": " / ".join(str(b["framework"]) for b in branches),
                "parameters": framework,
                "framework_configuration": {
                    "selection": framework,
                    "maximum_signal_age_days": configuration["maximum_signal_age_days"],
                },
                "substitution_note": configuration.get("substitution_note"),
                "predecessor": configuration.get("predecessor"),
            },
            defense=None,
        )
    signal_rows = configuration.get("selected_signal_bindings", ())
    signals = tuple(cast(list[dict[str, object]], signal_rows))
    model_request = cast(dict[str, object], configuration.get("model_request", {}))
    model_key = str(model_request.get("family_key", ""))
    try:
        model = methods.model(model_key)
        model_doc: dict[str, object] = {
            **model_request,
            "name": model.name,
            "algorithm_identity": model.algorithm_identity,
            "objective_semantics": model.objective_semantics,
            "execution_mode": model.execution_mode,
        }
    except (KeyError, LookupError, ValueError):
        model_doc = model_request
    strategy_request = cast(dict[str, object], configuration.get("strategy_request", {}))
    variant = str(strategy_request.get("variant_key", ""))
    preset_key = str(strategy_request.get("preset_key", ""))
    strategy = next((item for item in methods.strategies if item.variant_key == variant), None)
    preset = next(
        (
            item
            for item in methods.strategy_presets
            if item.strategy_variant_key == variant and item.preset_key == preset_key
        ),
        None,
    )
    strategy_doc: dict[str, object] = dict(strategy_request)
    if strategy is not None:
        strategy_doc.update(
            {
                "name": strategy.name,
                "research_hypothesis": strategy.research_hypothesis,
                "selection_semantics": strategy.selection_semantics,
            }
        )
    if preset is not None:
        strategy_doc.update(
            {
                "preset_name": preset.name,
                "preset_description": preset.description,
                "parameters": preset.parameters,
            }
        )
    defense_key = str(strategy_request.get("defense_variant_key", "none"))
    defense = next(
        (item for item in methods.defenses if item.variant_key == defense_key),
        None,
    )
    defense_doc: dict[str, object] | None = (
        None
        if defense is None
        else {
            "variant_key": defense.variant_key,
            "name": defense.name,
            "research_hypothesis": defense.research_hypothesis,
            "research_status": defense.research_status,
        }
    )
    return ProductMethodSnapshot(
        factors=factors,
        signals=signals,
        model=model_doc,
        strategy=strategy_doc,
        defense=defense_doc,
    )


def _retirement_tombstones(product_root: Path, product_key: str) -> tuple[Path, ...]:
    prefix = f".retiring-{product_key}-"
    return tuple(
        sorted(
            (
                item.resolve()
                for item in product_root.iterdir()
                if item.is_dir()
                and item.name.startswith(prefix)
                and item.resolve().is_relative_to(product_root)
            ),
            key=str,
        )
    )


def _remove_product_tree(path: Path) -> None:
    """Remove Product-owned payloads, including OneDrive read-only reparse directories."""

    if not path.exists():
        return

    def retry_writable(
        function: object,
        failing_path: str,
        error: BaseException,
    ) -> None:
        if not isinstance(error, PermissionError) or not callable(function):
            raise error
        os.chmod(failing_path, stat.S_IRWXU)
        function(failing_path)

    try:
        shutil.rmtree(path, onexc=retry_writable)
    except OSError as error:
        raise ProductManagementError("product_retirement_payload_cleanup_failed") from error
    if path.exists():
        raise ProductManagementError("product_retirement_payload_cleanup_failed")


def _canonical_strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(sorted({str(item) for item in value if str(item).strip()}))


def _downsample_indices(length: int, *, max_points: int) -> tuple[int, ...]:
    if length <= max_points:
        return tuple(range(length))
    raw = np.linspace(0, length - 1, num=max_points)
    return tuple(sorted({int(round(value)) for value in raw}))


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "ProductBacktestPoint",
    "ProductBacktestSnapshot",
    "ProductDetail",
    "ProductEvidenceSnapshot",
    "ProductLifecycleResult",
    "ProductManagementError",
    "ProductManagementService",
    "ProductMethodSnapshot",
    "ProductRecommendationMemberSnapshot",
    "ProductRecommendationSnapshot",
    "ProductRunSnapshot",
    "ProductSummary",
    "ProductVersionSnapshot",
]


def _has_newer_failure(
    connection: Connection,
    *,
    product_version_id: uuid.UUID,
    decision_session: date,
    published_at: datetime,
) -> bool:
    """Only an unresolved failure after this publication degrades its status."""
    return (
        connection.scalar(
            select(_RUN.c.product_run_id)
            .where(
                _RUN.c.product_version_id == product_version_id,
                _RUN.c.status == "failed",
                _RUN.c.decision_session >= decision_session,
                _RUN.c.finished_at > published_at,
            )
            .limit(1)
        )
        is not None
    )


def _dated_symbols(connection, members, day):
    from sqlalchemy import or_

    identifiers = V024_METADATA.tables["catalog.identifier_interval"]
    ids = {m["security_sid"] for m in members if m["security_sid"] is not None}
    if not ids:
        return {}
    rows = connection.execute(
        select(identifiers.c.security_sid, identifiers.c.identifier_value).where(
            identifiers.c.security_sid.in_(ids),
            identifiers.c.identifier_type == "provider_symbol",
            or_(identifiers.c.valid_from.is_(None), identifiers.c.valid_from <= day),
            or_(identifiers.c.valid_to.is_(None), identifiers.c.valid_to > day),
        )
    )
    choices = {}
    for sid, symbol in rows:
        choices.setdefault(sid, set()).add(symbol)
    return {sid: next(iter(values)) for sid, values in choices.items() if len(values) == 1}
