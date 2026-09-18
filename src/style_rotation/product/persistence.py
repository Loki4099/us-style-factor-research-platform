"""Typed payloads stored by the v0.24 Product persistence boundary."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from style_rotation.catalog.products import current_product_registry
from style_rotation.core.canonical import sha256_hexdigest

Sha256 = str
ScheduleKey = Literal["daily", "weekly", "monthly"]
CostProfileKey = Literal["standard_10bps_per_side", "stress_20bps_per_side"]
MemberRole = Literal["risk", "defense", "reserve"]


class _StrictProductModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _is_aware(value: datetime) -> bool:
    return value.tzinfo is not None and value.utcoffset() is not None


def _require_canonical_strings(values: tuple[str, ...], *, label: str) -> None:
    if not values or values != tuple(sorted(set(values))):
        raise ValueError(f"{label} must be non-empty, unique, and sorted")
    if any(not value.strip() for value in values):
        raise ValueError(f"{label} contains a blank value")


def _contract_identity_fingerprint(
    document: dict[str, object],
    fields: tuple[str, ...],
    *,
    aliases: dict[str, str] | None = None,
) -> str:
    aliases = aliases or {}
    identity: dict[str, object] = {}
    for field in fields:
        document_field = aliases.get(field, field)
        if document_field not in document:
            raise ValueError(f"Product identity field is absent: {field}")
        identity[field] = document[document_field]
    return sha256_hexdigest(identity)


class ProductDefinitionSeed(_StrictProductModel):
    product_key: str = Field(pattern=r"^[a-z][a-z0-9_-]{2,95}$")
    display_name: str = Field(min_length=1, max_length=240)
    description: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def validate_display(self) -> Self:
        if not self.display_name.strip():
            raise ValueError("Product display name is blank")
        return self


class ProductAssetSelectionIdentity(_StrictProductModel):
    mode: Literal["all_pool", "subset"]
    security_sids: tuple[UUID, ...] = ()

    @model_validator(mode="after")
    def validate_selection(self) -> Self:
        canonical = tuple(sorted(set(self.security_sids), key=str))
        if canonical != self.security_sids:
            raise ValueError("Product Security selection is not canonical")
        if self.mode == "all_pool" and self.security_sids:
            raise ValueError("Product all-pool selection cannot store a fixed member list")
        if self.mode == "subset" and not self.security_sids:
            raise ValueError("Product subset selection cannot be empty")
        return self


class ProductResearchEvidencePartition(_StrictProductModel):
    cost_profile_key: CostProfileKey
    object_uri: str = Field(min_length=1)
    payload_hash: Sha256 = Field(pattern=r"^[0-9a-f]{64}$")
    row_count: int = Field(gt=0)
    coverage_start: date
    coverage_end: date

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.coverage_end < self.coverage_start:
            raise ValueError("Product evidence partition window is reversed")
        return self


class ProductResearchEvidence(_StrictProductModel):
    source_experiment_identity: str = Field(min_length=1, max_length=256)
    source_plan_fingerprint: Sha256 = Field(pattern=r"^[0-9a-f]{64}$")
    decision_schedule_key: ScheduleKey
    market_execution_environment_key: str = Field(min_length=1, max_length=160)
    benchmark_policy_key: str = Field(min_length=1, max_length=160)
    benchmark_subject_security_key: str = Field(min_length=1, max_length=160)
    benchmark_dataset_revision_id: UUID
    coverage_start: date
    coverage_end: date
    manifest_uri: str = Field(min_length=1)
    manifest_hash: Sha256 = Field(pattern=r"^[0-9a-f]{64}$")
    resolved_configuration: dict[str, object]
    metrics_document: dict[str, object]
    evaluation_windows: dict[str, object]
    lineage_document: dict[str, object]
    warning_codes: tuple[str, ...] = ()
    partitions: tuple[ProductResearchEvidencePartition, ...]
    promoted_at: datetime

    @model_validator(mode="after")
    def validate_evidence(self) -> Self:
        if self.coverage_end < self.coverage_start:
            raise ValueError("Product evidence window is reversed")
        if not _is_aware(self.promoted_at):
            raise ValueError("Product evidence promotion timestamp must be timezone-aware")
        expected_costs = {"standard_10bps_per_side", "stress_20bps_per_side"}
        if {item.cost_profile_key for item in self.partitions} != expected_costs:
            raise ValueError("Product evidence requires both canonical cost profiles")
        if len(self.partitions) != 2:
            raise ValueError("Product evidence contains duplicate cost profiles")
        if any(
            item.coverage_start != self.coverage_start
            or item.coverage_end != self.coverage_end
            for item in self.partitions
        ):
            raise ValueError("Product evidence cost-profile windows are not aligned")
        if len({item.row_count for item in self.partitions}) != 1:
            raise ValueError("Product evidence cost-profile grids are not aligned")
        if self.warning_codes != tuple(sorted(set(self.warning_codes))):
            raise ValueError("Product evidence warning codes are not canonical")
        return self

    @property
    def row_count(self) -> int:
        return sum(item.row_count for item in self.partitions)

    @property
    def evidence_fingerprint(self) -> str:
        return sha256_hexdigest(
            {
                "source_experiment_identity": self.source_experiment_identity,
                "source_plan_fingerprint": self.source_plan_fingerprint,
                "decision_schedule_key": self.decision_schedule_key,
                "market_execution_environment_key": (
                    self.market_execution_environment_key
                ),
                "benchmark_policy_key": self.benchmark_policy_key,
                "benchmark_subject_security_key": (
                    self.benchmark_subject_security_key
                ),
                "benchmark_dataset_revision_id": self.benchmark_dataset_revision_id,
                "coverage_start": self.coverage_start,
                "coverage_end": self.coverage_end,
                "resolved_configuration": self.resolved_configuration,
                "metrics_document": self.metrics_document,
                "evaluation_windows": self.evaluation_windows,
                "lineage_document": self.lineage_document,
                "warning_codes": self.warning_codes,
                "partitions": tuple(
                    {
                        "cost_profile_key": item.cost_profile_key,
                        "row_count": item.row_count,
                        "coverage_start": item.coverage_start,
                        "coverage_end": item.coverage_end,
                    }
                    for item in self.partitions
                ),
            }
        )


class ProductVersionIdentity(_StrictProductModel):
    stable_product_key: str = Field(pattern=r"^[a-z][a-z0-9_-]{2,95}$")
    contract_release_sha256: Sha256 = Field(pattern=r"^[0-9a-f]{64}$")
    product_research_evidence_fingerprint: Sha256 = Field(pattern=r"^[0-9a-f]{64}$")
    research_asset_pool_revision_id: UUID
    factor_definition_ids: tuple[str, ...]
    signal_transformation_fingerprints: tuple[Sha256, ...]
    model_family_and_preset_keys: tuple[str, ...]
    strategy_and_defense_preset_keys: tuple[str, ...]
    decision_schedule_key: ScheduleKey
    backtest_policy_key: str = Field(min_length=1, max_length=160)
    market_execution_environment_key: str = Field(min_length=1, max_length=160)
    benchmark_policy_key: str = Field(min_length=1, max_length=160)
    research_asset_selection_identity: ProductAssetSelectionIdentity
    production_usage_profile_key: Literal["production_current"] = "production_current"
    production_activation_channel: str = Field(min_length=1, max_length=160)
    production_asset_selection_identity: ProductAssetSelectionIdentity
    resolved_configuration: dict[str, object]

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        _require_canonical_strings(self.factor_definition_ids, label="factor_definition_ids")
        _require_canonical_strings(
            self.signal_transformation_fingerprints,
            label="signal_transformation_fingerprints",
        )
        if any(len(value) != 64 for value in self.signal_transformation_fingerprints):
            raise ValueError("Signal transformation fingerprint is not SHA-256")
        _require_canonical_strings(
            self.model_family_and_preset_keys,
            label="model_family_and_preset_keys",
        )
        _require_canonical_strings(
            self.strategy_and_defense_preset_keys,
            label="strategy_and_defense_preset_keys",
        )
        if (
            self.research_asset_selection_identity.mode
            != self.production_asset_selection_identity.mode
        ):
            raise ValueError("Research and production Product selection modes differ")
        if self.research_asset_selection_identity.mode == "subset" and (
            self.research_asset_selection_identity.security_sids
            != self.production_asset_selection_identity.security_sids
        ):
            raise ValueError("Research and production Product subsets differ")
        return self

    @property
    def semantic_fingerprint(self) -> str:
        return _contract_identity_fingerprint(
            self.model_dump(mode="json"),
            current_product_registry().identity.semantic_identity_fields,
        )


class ProductModelStateRecord(_StrictProductModel):
    product_version_id: UUID
    model_member_id: str = Field(min_length=1, max_length=160)
    decision_session: date
    decision_cutoff_at: datetime
    known_at: datetime
    feature_schema_id: str = Field(min_length=1, max_length=160)
    training_start: date
    training_end: date
    asset_pool_revision_id: UUID
    source_signal_dataset_id: UUID
    state_schema_version: str = Field(min_length=1, max_length=64)
    state_payload_hash: Sha256 = Field(pattern=r"^[0-9a-f]{64}$")
    state_payload_uri: str = Field(min_length=1)
    input_revision_ids: tuple[UUID, ...]
    published_at: datetime

    @model_validator(mode="after")
    def validate_state(self) -> Self:
        if self.training_end < self.training_start:
            raise ValueError("Product Model State training window is reversed")
        timestamps = (self.decision_cutoff_at, self.known_at, self.published_at)
        if not all(_is_aware(value) for value in timestamps):
            raise ValueError("Product Model State timestamps must be timezone-aware")
        if self.known_at > self.decision_cutoff_at:
            raise ValueError("Product Model State was not known at the decision cutoff")
        if not self.input_revision_ids or self.input_revision_ids != tuple(
            sorted(set(self.input_revision_ids), key=str)
        ):
            raise ValueError("Product Model State input revisions are not canonical")
        return self

    @property
    def model_state_fingerprint(self) -> str:
        return _contract_identity_fingerprint(
            self.model_dump(mode="json"),
            current_product_registry().runtime_identity_policy.model_state_identity_fields,
        )


class ProductRecommendationMember(_StrictProductModel):
    member_role: MemberRole
    member_key: str = Field(min_length=1, max_length=160)
    security_sid: UUID | None = None
    reserve_balance_key: str | None = Field(default=None, max_length=160)
    rank: int | None = Field(default=None, ge=1)
    score: float | None = None
    selected: bool
    retained_by_buffer: bool
    target_weight: float = Field(ge=0, le=1)
    missing_reason: str | None = Field(default=None, max_length=160)

    @model_validator(mode="after")
    def validate_member(self) -> Self:
        is_security = self.security_sid is not None and self.reserve_balance_key is None
        is_reserve = self.security_sid is None and self.reserve_balance_key is not None
        if self.member_role in {"risk", "defense"} and not is_security:
            raise ValueError("Risk and defense members require one Security identity")
        if self.member_role == "reserve" and not is_reserve:
            raise ValueError("Reserve members require one reserve balance identity")
        if self.score is not None and not math.isfinite(self.score):
            raise ValueError("Product recommendation score is not finite")
        if not math.isfinite(self.target_weight):
            raise ValueError("Product recommendation weight is not finite")
        return self


class ProductRecommendationRecord(_StrictProductModel):
    product_version_id: UUID
    decision_session: date
    decision_cutoff_at: datetime
    data_known_at: datetime
    published_at: datetime
    effective_session: date
    asset_pool_revision_id: UUID
    quality_gate_id: UUID
    schedule_id: UUID
    signal_transformation_fingerprint: Sha256 = Field(pattern=r"^[0-9a-f]{64}$")
    product_model_state_id: UUID | None = None
    strategy_identity: Sha256 = Field(pattern=r"^[0-9a-f]{64}$")
    warning_codes: tuple[str, ...] = ()
    members: tuple[ProductRecommendationMember, ...]

    @model_validator(mode="after")
    def validate_recommendation(self) -> Self:
        if not all(
            _is_aware(value)
            for value in (self.decision_cutoff_at, self.data_known_at, self.published_at)
        ):
            raise ValueError("Product recommendation timestamps must be timezone-aware")
        if self.data_known_at > self.decision_cutoff_at:
            raise ValueError("Product recommendation input was not known at the cutoff")
        keys = tuple((item.member_role, item.member_key) for item in self.members)
        if not keys or keys != tuple(sorted(set(keys))):
            raise ValueError("Product recommendation members are not canonical")
        if not math.isclose(
            sum(item.target_weight for item in self.members),
            1.0,
            rel_tol=0.0,
            abs_tol=1e-12,
        ):
            raise ValueError("Product recommendation target weights do not sum to one")
        if self.warning_codes != tuple(sorted(set(self.warning_codes))):
            raise ValueError("Product recommendation warning codes are not canonical")
        return self

    @property
    def recommendation_fingerprint(self) -> str:
        return _contract_identity_fingerprint(
            self.model_dump(mode="json"),
            current_product_registry().runtime_identity_policy.recommendation_identity_fields,
            aliases={"ordered_member_content": "members"},
        )
