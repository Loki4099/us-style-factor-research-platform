"""Explicit frozen-candidate promotion attachments; never activate a release or product."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Connection, Engine, select

from style_rotation.catalog.products import ProductRegistry, RotationParentCandidateSeed
from style_rotation.catalog.research_methods import ResearchMethodRegistry
from style_rotation.config.contract_release import load_contract_release
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.experiment.run_context import ResolvedRunInputs
from style_rotation.experiment.runtime import ExperimentCellResult, ExperimentTaskSnapshot
from style_rotation.factor.materialization import FactorMaterializationResult
from style_rotation.persistence.v024_schema import V024_METADATA
from style_rotation.product.persistence import (
    ProductResearchEvidence,
    ProductResearchEvidencePartition,
    ProductVersionIdentity,
)
from style_rotation.product.promotion import (
    ProductPromotionError,
    _resolve_cohort,
    _selected_signal_bindings,
)
from style_rotation.product.timing import ProductTimingConfiguration, ProductTimingStore
from style_rotation.product.timing_evidence import TimingEvidenceStore, capture_timing_evidence
from style_rotation.product.timing_inputs import product_timing_stream_from_factors
from style_rotation.product.timing_service import TimingProductBinding

_VERSION = V024_METADATA.tables["product.product_version"]
_EVIDENCE = V024_METADATA.tables["product.research_evidence"]
_PARTITION = V024_METADATA.tables["product.research_evidence_partition"]


class RotationPromotionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    manifest_path: Path
    candidate_key: str
    role: Literal["parent", "overlay"]
    parent_product_version_id: UUID | None = None
    anchor_security_sid: UUID | None = None
    timing_input_activation_channel: str | None = None


@dataclass(frozen=True)
class PreparedRotationPromotion:
    release_sha256: str
    methods: ResearchMethodRegistry
    document: dict[str, object]
    timing_factor_id: str | None


def prepare_rotation_promotion(
    snapshot: ExperimentTaskSnapshot,
    *,
    source_run_id: UUID,
    product_key: str,
    request: RotationPromotionRequest,
    inputs: ResolvedRunInputs,
    evidence_store: TimingEvidenceStore,
    timing_factors: FactorMaterializationResult | None = None,
) -> PreparedRotationPromotion:
    result = snapshot.result
    if (
        snapshot.status != "completed"
        or result is None
        or not snapshot.promotion_allowed
        or result.branch_failures
    ):
        raise ProductPromotionError("product_promotion_requires_complete_experiment")
    release = load_contract_release(request.manifest_path)
    checksum = sha256(request.manifest_path.read_bytes()).hexdigest()
    if (
        release.contract_version != "0.25.0"
        or result.context.contract_release_sha256 != checksum
        or inputs.context.run_context_id != result.context.run_context_id
    ):
        raise ProductPromotionError("rotation_promotion_requires_exact_candidate_run_context")
    paths = {item.kind: request.manifest_path.parent / item.path for item in release.components}
    registry = ProductRegistry.model_validate_json(paths["products"].read_bytes())
    methods = ResearchMethodRegistry.model_validate_json(paths["research_methods"].read_bytes())
    matches = [
        item for item in registry.deployment_candidates if item.product_key == request.candidate_key
    ]
    if len(matches) != 1:
        raise ProductPromotionError("rotation_promotion_candidate_is_absent")
    candidate = matches[0]
    cohort = _resolve_cohort(result.cells, source_run_id)
    selected = cohort[0]
    bindings = _selected_signal_bindings(
        result.signals.manifest_path,
        materialization_id=result.signals.materialization_id,
        dataset_id=result.signals.dataset_id,
        ordered_signal_definition_ids=selected.strategy.source_model_request.ordered_signal_definition_ids,
    )
    _validate_parent(candidate.parent, selected, inputs, bindings)
    document: dict[str, object] = {
        "rotation_promotion": {
            "schema": "rotation_product_promotion.v1",
            "candidate_key": candidate.product_key,
            "source_strategy_key": candidate.source_strategy_key,
            "research_cutoff": candidate.research_cutoff,
            "deployment_grade": candidate.deployment_grade,
            "role": request.role,
        },
    }
    if request.role == "parent":
        if (
            any(cell.timing is not None for cell in cohort)
            or request.parent_product_version_id is not None
            or request.anchor_security_sid is not None
            or request.timing_input_activation_channel is not None
        ):
            raise ProductPromotionError("rotation_parent_must_be_unscaled")
        document["rotation_parent"] = candidate.parent.model_dump(mode="json")
        return PreparedRotationPromotion(checksum, methods, document, None)

    timing = selected.timing
    frozen = candidate.timing
    if (
        frozen is None
        or timing is None
        or request.parent_product_version_id is None
        or request.anchor_security_sid is None
        or product_key != candidate.product_key.lower()
    ):
        raise ProductPromotionError("rotation_overlay_binding_is_incomplete")
    method = next(
        item for item in methods.market_timing_methods if item.method_key == frozen.method_key
    )
    if (
        timing.method != method
        or timing.stream.binding.factor_definition_id != frozen.factor_definition_id
        or timing.stream.binding.anchor_security != frozen.anchor_security
    ):
        raise ProductPromotionError("rotation_overlay_differs_from_frozen_candidate")
    # The input must name a published Dataset revision, not a temporary series label.
    try:
        UUID(timing.stream.binding.factor_series_revision_id)
    except ValueError as error:
        raise ProductPromotionError("rotation_overlay_factor_revision_is_not_published") from error
    configuration = ProductTimingConfiguration(
        product_version_id=UUID(int=0),
        contract_release_sha256=checksum,
        method=method,
        factor_definition_id=frozen.factor_definition_id,
        anchor_security=frozen.anchor_security,
        anchor_security_sid=request.anchor_security_sid,
        parent_source="cross_sectional",
        parent_schedule=candidate.parent.frequency,
        parent_configuration_fingerprint=sha256_hexdigest(candidate.parent.model_dump(mode="json")),
        history_start_session=timing.stream.events[0].observation.session_date,
    )
    if timing_factors is None or timing_factors.context.contract_release_sha256 != checksum:
        raise ProductPromotionError("rotation_overlay_requires_published_anchor_factors")
    _validate_input_channel(request.timing_input_activation_channel, timing_factors)
    materialized_stream = product_timing_stream_from_factors(
        configuration,
        timing_factors,
        decision_cutoffs={
            event.observation.session_date: event.observation.decision_cutoff
            for event in timing.stream.events
        },
    )
    if materialized_stream != timing.stream:
        raise ProductPromotionError("rotation_overlay_published_factor_stream_differs")
    evidence = capture_timing_evidence(
        snapshot, source_experiment_run_id=source_run_id, inputs=inputs
    )
    # The own version ID is derived later from the complete evidence, avoiding a hash cycle.
    document["market_timing"] = {
        "configuration": configuration.model_dump(mode="json", exclude={"product_version_id"}),
        "parent_product_version_id": str(request.parent_product_version_id),
        "rotation_parent": candidate.parent.model_dump(mode="json"),
        "research_evidence_fingerprint": evidence.fingerprint,
        "overlay_fingerprint": evidence.overlay_fingerprint,
        "factor_run_context_id": timing_factors.context.run_context_id,
        "factor_quality_gate_id": str(timing_factors.context.quality_gate_id),
        "input_activation_channel": request.timing_input_activation_channel,
    }
    evidence_store.save(evidence)
    return PreparedRotationPromotion(checksum, methods, document, frozen.factor_definition_id)


def _validate_input_channel(channel: str | None, factors: FactorMaterializationResult) -> None:
    lanes = [
        lane
        for lane in PRODUCTION_LANES.values()
        if lane.activation_channel == channel
        and lane.market_key == "CN"
        and lane.instrument_family == "etf"
    ]
    if len(lanes) != 1:
        raise ProductPromotionError("rotation_timing_input_channel_is_not_registered")
    lane = lanes[0]
    context = factors.context
    expected = (
        lane.research_source_channel
        if context.profile == "research_backtest"
        else lane.activation_channel
    )
    if context.activation_channel != expected:
        raise ProductPromotionError("rotation_timing_input_channel_differs_from_anchor_evidence")


def _validate_parent(
    frozen: RotationParentCandidateSeed,
    selected: ExperimentCellResult,
    inputs: ResolvedRunInputs,
    bindings: tuple[dict[str, object], ...],
) -> None:
    context = inputs.context
    states = {
        state.security_key
        for state in context.security_asset_states
        if state.security_sid in context.available_security_sids
    }
    if (
        context.asset_selection_mode != frozen.asset_selection_mode
        or states != set(frozen.security_allowlist)
        or context.market_keys != ("CN",)
        or context.instrument_families != ("etf",)
    ):
        raise ProductPromotionError("rotation_parent_asset_selection_differs")
    model = selected.strategy.source_model_request
    strategy = selected.strategy.request
    if (
        model.family_key != frozen.model_family_key
        or model.training_preset_key != frozen.training_preset_key
        or model.target_key != frozen.target_key
        or model.dimension_keys
        or selected.strategy.schedule.schedule_key != frozen.frequency
        or strategy.variant_key != "cross_section_rank_top_k_etf"
        or strategy.preset_key != f"k{frozen.top_k}"
        or strategy.research_mode != "formal"
        or strategy.defense_variant_key != "none"
    ):
        raise ProductPromotionError("rotation_parent_model_or_strategy_differs")
    expected_transforms = (
        [{"transform": "cs_rank", "direction": 1}, {"transform": "signed_view", "direction": 1}]
        if frozen.factor_transform == "cs_rank_centered"
        else []
    )
    if tuple(
        item.get("source_factor_definition_id") for item in bindings
    ) != frozen.factor_definition_ids or any(
        item.get("ordered_transform_document") != expected_transforms
        or item.get("axis") != "security_panel"
        for item in bindings
    ):
        raise ProductPromotionError("rotation_parent_ordered_factor_recipe_differs")


def timing_configuration_from_version(
    version_id: UUID, version: ProductVersionIdentity
) -> ProductTimingConfiguration | None:
    raw = version.resolved_configuration.get("market_timing")
    if raw is None:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("configuration"), dict):
        raise ProductPromotionError("rotation_timing_configuration_is_incomplete")
    configuration = ProductTimingConfiguration.model_validate(
        {
            **raw["configuration"],
            "product_version_id": version_id,
        }
    )
    if (
        configuration.contract_release_sha256 != version.contract_release_sha256
        or configuration.parent_schedule != version.decision_schedule_key
    ):
        raise ProductPromotionError("rotation_timing_version_identity_differs")
    parent = RotationParentCandidateSeed.model_validate(raw.get("rotation_parent"))
    if (
        sha256_hexdigest(parent.model_dump(mode="json"))
        != configuration.parent_configuration_fingerprint
    ):
        raise ProductPromotionError("rotation_timing_parent_identity_differs")
    return configuration


def persist_rotation_configuration(
    connection: Connection,
    version_id: UUID,
    version: ProductVersionIdentity,
    *,
    require_existing: bool = False,
) -> None:
    configuration = timing_configuration_from_version(version_id, version)
    if configuration is None:
        return
    raw = cast(dict[str, object], version.resolved_configuration["market_timing"])
    parent_id = UUID(str(raw.get("parent_product_version_id")))
    if parent_id == version_id:
        raise ProductPromotionError("rotation_timing_cannot_reference_itself")
    table = _VERSION
    row = (
        connection.execute(
            select(table).where(table.c.product_version_id == parent_id).with_for_update()
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ProductPromotionError("rotation_timing_parent_version_is_absent")
    parent = _version_identity(connection, dict(row))
    frozen = parent.resolved_configuration.get("rotation_parent")
    if (
        frozen != raw["rotation_parent"]
        or "market_timing" in parent.resolved_configuration
        or parent.contract_release_sha256 != version.contract_release_sha256
        or parent.production_activation_channel != version.production_activation_channel
        or parent.production_asset_selection_identity != version.production_asset_selection_identity
    ):
        raise ProductPromotionError("rotation_timing_parent_version_differs")
    ProductTimingStore.register_on_connection(
        connection, configuration, allow_insert=not require_existing
    )


def restore_timing_product_binding(
    engine: Engine, version_id: UUID, *, evidence_store: TimingEvidenceStore
) -> TimingProductBinding:
    """Recover an explicitly selected immutable version; do not infer active deployments."""
    table = _VERSION
    with engine.connect() as connection:
        row = (
            connection.execute(select(table).where(table.c.product_version_id == version_id))
            .mappings()
            .one()
        )
        version = _version_identity(connection, dict(row))
        configuration = timing_configuration_from_version(version_id, version)
        if configuration is None:
            raise ProductPromotionError("rotation_product_has_no_timing")
        raw = cast(dict[str, object], version.resolved_configuration["market_timing"])
        parent_id = UUID(str(raw["parent_product_version_id"]))
        parent_row = (
            connection.execute(select(table).where(table.c.product_version_id == parent_id))
            .mappings()
            .one()
        )
        parent = _version_identity(connection, dict(parent_row))
        if (
            parent_id == version_id
            or parent.resolved_configuration.get("rotation_parent") != raw["rotation_parent"]
            or "market_timing" in parent.resolved_configuration
            or parent.contract_release_sha256 != version.contract_release_sha256
            or parent.production_activation_channel != version.production_activation_channel
            or parent.production_asset_selection_identity
            != version.production_asset_selection_identity
        ):
            raise ProductPromotionError("rotation_timing_parent_version_differs")
    if ProductTimingStore(engine).configuration(version_id) != configuration:
        raise ProductPromotionError("rotation_timing_persisted_configuration_differs")
    evidence = evidence_store.load(str(raw["research_evidence_fingerprint"]))
    if (
        evidence.overlay_fingerprint != raw["overlay_fingerprint"]
        or evidence.contract_release_sha256 != configuration.contract_release_sha256
        or evidence.method != configuration.method
        or evidence.input_binding.factor_definition_id != configuration.factor_definition_id
        or evidence.input_binding.anchor_security != configuration.anchor_security
        or evidence.events[0].observation.session_date != configuration.history_start_session
    ):
        raise ProductPromotionError("rotation_timing_owned_evidence_differs")
    return TimingProductBinding(
        version.stable_product_key,
        version_id,
        version.production_activation_channel,
        parent_id,
        _restored_input_channel(raw),
    )


def _restored_input_channel(raw: dict[str, object]) -> str:
    channel = raw.get("input_activation_channel")
    if not isinstance(channel, str) or channel not in {
        lane.activation_channel
        for lane in PRODUCTION_LANES.values()
        if lane.market_key == "CN" and lane.instrument_family == "etf"
    }:
        raise ProductPromotionError("rotation_timing_input_channel_is_not_registered")
    return channel


def _version_identity(connection: Connection, row: dict[str, object]) -> ProductVersionIdentity:
    version = ProductVersionIdentity.model_validate(
        {key: row[key] for key in ProductVersionIdentity.model_fields}
    )
    if version.semantic_fingerprint != row["semantic_fingerprint"]:
        raise ProductPromotionError("rotation_product_version_payload_is_corrupt")
    # resolved_configuration is bound transitively through the evidence fingerprint,
    # not directly by the existing version identity fields. Verify that link too.
    evidence_row = (
        connection.execute(
            select(_EVIDENCE).where(_EVIDENCE.c.product_version_id == row["product_version_id"])
        )
        .mappings()
        .one()
    )
    partitions = (
        connection.execute(
            select(_PARTITION)
            .where(
                _PARTITION.c.product_research_evidence_id
                == evidence_row["product_research_evidence_id"]
            )
            .order_by(_PARTITION.c.cost_profile_key)
        )
        .mappings()
        .all()
    )
    evidence = ProductResearchEvidence.model_validate(
        {
            **{
                key: evidence_row[key]
                for key in ProductResearchEvidence.model_fields
                if key != "partitions"
            },
            "partitions": [
                {key: partition[key] for key in ProductResearchEvidencePartition.model_fields}
                for partition in partitions
            ],
        }
    )
    if (
        evidence.evidence_fingerprint != version.product_research_evidence_fingerprint
        or evidence.evidence_fingerprint != evidence_row["evidence_fingerprint"]
        or evidence.resolved_configuration != version.resolved_configuration
    ):
        raise ProductPromotionError("rotation_product_version_payload_is_corrupt")
    return version
