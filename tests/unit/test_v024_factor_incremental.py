from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.incremental import (
    DependencyRevisionImpact,
    ImpactRange,
    plan_factor_impact,
)
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.library_contracts import FactorDefinition
from style_rotation.factor.revision import (
    FactorDatasetRevisionManifest,
    FactorDefinitionRevisionBinding,
    FactorRevisionPartition,
)
from style_rotation.factor.series import (
    FactorDependency,
    FactorSeriesIdentity,
    FactorSeriesRevision,
    factor_definition_semantic_fingerprint,
)


@dataclass(frozen=True)
class _ImpactSource:
    impacts: dict[str, DependencyRevisionImpact]
    population_equivalent: bool = True

    def dependency_change(
        self,
        previous: FactorDependency,
        current: FactorDependency,
    ) -> DependencyRevisionImpact:
        assert previous.role == current.role
        return self.impacts[current.role]

    def asset_pool_population_equivalent(self, **_kwargs: object) -> bool:
        return self.population_equivalent


def test_exact_dependency_extension_reuses_every_closed_year() -> None:
    definition, identity, parent, manifest = _parent_fixture(years=(2022, 2023))
    plan = plan_factor_impact(
        factor_series_id=identity.factor_series_id,
        definition=definition,
        requested_start=date(2022, 1, 3),
        requested_end=date(2024, 12, 31),
        current_asset_pool_revision_id=parent.asset_pool_revision_id,
        current_dependencies=parent.dependencies,
        parent=parent,
        parent_manifest=manifest,
        trading_sessions=_sessions(2022, 2024),
        usage_profile="research_backtest",
        impact_source=None,
    )

    assert plan.mode == "append"
    assert plan.computation_start == date(2024, 1, 1)
    assert plan.reusable_partition_keys == tuple(
        item.partition_key for item in manifest.partitions
    )
    assert plan.affected_parent_partition_keys == ()


def test_historical_revision_propagates_through_history_window_and_whole_partitions() -> None:
    definition, identity, parent, manifest = _parent_fixture(years=(2022, 2023, 2024, 2025))
    previous = parent.dependencies[1]
    current = FactorDependency(
        role=previous.role,
        dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "dataset:valuation:new"),
        revision_fingerprint=sha256_hexdigest({"dataset": "valuation:new"}),
    )
    dependencies = (parent.dependencies[0], current)
    source = _ImpactSource(
        {
            "valuation_market": DependencyRevisionImpact(
                role="valuation_market",
                previous_dataset_revision_id=previous.dataset_revision_id,
                current_dataset_revision_id=current.dataset_revision_id,
                change_kind="historical_revision",
                affected_ranges=(ImpactRange(date(2023, 12, 29), date(2023, 12, 29)),),
                changed_partition_keys=(
                    "domain=market_daily_bar/year=2023/subject_bucket=0000",
                ),
            )
        }
    )
    plan = plan_factor_impact(
        factor_series_id=identity.factor_series_id,
        definition=definition,
        requested_start=date(2022, 1, 3),
        requested_end=date(2025, 12, 31),
        current_asset_pool_revision_id=parent.asset_pool_revision_id,
        current_dependencies=dependencies,
        parent=parent,
        parent_manifest=manifest,
        trading_sessions=_sessions(2022, 2025),
        usage_profile="research_backtest",
        impact_source=source,
    )

    assert definition.history.required_history_sessions == 5
    assert plan.mode == "historical_revision"
    assert plan.affected_ranges == (ImpactRange(date(2023, 12, 29), date(2024, 1, 5)),)
    assert {"year=2023", "year=2024"} == {
        f"year={key.split('year=')[1][:4]}" for key in plan.affected_parent_partition_keys
    }
    assert plan.computation_start == date(2023, 1, 3)
    assert plan.computation_end == date(2024, 12, 31)
    assert len(plan.reusable_partition_keys) == 2
    assert any("year=2022" in key for key in plan.reusable_partition_keys)
    assert any("year=2025" in key for key in plan.reusable_partition_keys)


def test_calendar_history_revision_invalidates_every_later_partition() -> None:
    definition, identity, parent, manifest = _parent_fixture(years=(2022, 2023, 2024))
    previous = parent.dependencies[0]
    current = FactorDependency(
        role="calendar",
        dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "dataset:calendar:new"),
        revision_fingerprint=sha256_hexdigest({"dataset": "calendar:new"}),
    )
    source = _ImpactSource(
        {
            "calendar": DependencyRevisionImpact(
                role="calendar",
                previous_dataset_revision_id=previous.dataset_revision_id,
                current_dataset_revision_id=current.dataset_revision_id,
                change_kind="historical_revision",
                affected_ranges=(ImpactRange(date(2023, 1, 3), date(2023, 12, 29)),),
                changed_partition_keys=(
                    "domain=calendar_session/year=2023/subject_bucket=0000",
                ),
            )
        }
    )
    plan = plan_factor_impact(
        factor_series_id=identity.factor_series_id,
        definition=definition,
        requested_start=date(2022, 1, 3),
        requested_end=date(2024, 12, 31),
        current_asset_pool_revision_id=parent.asset_pool_revision_id,
        current_dependencies=(current, parent.dependencies[1]),
        parent=parent,
        parent_manifest=manifest,
        trading_sessions=_sessions(2022, 2024),
        usage_profile="research_backtest",
        impact_source=source,
    )

    assert plan.affected_ranges == (ImpactRange(date(2023, 1, 3), date(2024, 12, 31)),)
    assert len(plan.affected_parent_partition_keys) == 2
    assert len(plan.reusable_partition_keys) == 1
    assert "year=2022" in plan.reusable_partition_keys[0]


def test_recursive_factor_historical_revision_propagates_to_revision_end() -> None:
    _, identity, parent, manifest = _parent_fixture(years=(2022, 2023, 2024, 2025))
    definition = next(
        item
        for item in load_factor_registry().definitions
        if item.definition_id == "core.rsi.w14"
    )
    previous = parent.dependencies[1]
    current = FactorDependency(
        role=previous.role,
        dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "dataset:rsi:new"),
        revision_fingerprint=sha256_hexdigest({"dataset": "rsi:new"}),
    )
    source = _ImpactSource(
        {
            "valuation_market": DependencyRevisionImpact(
                role="valuation_market",
                previous_dataset_revision_id=previous.dataset_revision_id,
                current_dataset_revision_id=current.dataset_revision_id,
                change_kind="historical_revision",
                affected_ranges=(ImpactRange(date(2023, 6, 1), date(2023, 6, 1)),),
                changed_partition_keys=("domain=market_daily_bar/year=2023",),
            )
        }
    )

    plan = plan_factor_impact(
        factor_series_id=identity.factor_series_id,
        definition=definition,
        requested_start=date(2022, 1, 3),
        requested_end=date(2025, 12, 31),
        current_asset_pool_revision_id=parent.asset_pool_revision_id,
        current_dependencies=(parent.dependencies[0], current),
        parent=parent,
        parent_manifest=manifest,
        trading_sessions=_sessions(2022, 2025),
        usage_profile="research_backtest",
        impact_source=source,
        requires_full_history=True,
    )

    assert plan.affected_ranges == (ImpactRange(date(2023, 6, 1), date(2025, 12, 31)),)
    assert plan.computation_end == date(2025, 12, 31)
    assert "recursive_history_propagated_to_revision_end" in plan.reason_codes


def test_unproven_population_change_fails_closed_to_full_rebuild() -> None:
    definition, identity, parent, manifest = _parent_fixture(years=(2022, 2023))
    plan = plan_factor_impact(
        factor_series_id=identity.factor_series_id,
        definition=definition,
        requested_start=date(2022, 1, 3),
        requested_end=date(2023, 12, 29),
        current_asset_pool_revision_id=uuid.uuid4(),
        current_dependencies=parent.dependencies,
        parent=parent,
        parent_manifest=manifest,
        trading_sessions=_sessions(2022, 2023),
        usage_profile="research_backtest",
        impact_source=_ImpactSource({}, population_equivalent=False),
    )

    assert plan.mode == "full_rebuild"
    assert plan.reusable_partition_keys == ()
    assert plan.reason_codes == ("asset_pool_population_changed_or_unproven",)


def test_impact_plan_fingerprint_is_deterministic() -> None:
    definition, identity, parent, manifest = _parent_fixture(years=(2022, 2023))
    kwargs = {
        "factor_series_id": identity.factor_series_id,
        "definition": definition,
        "requested_start": date(2022, 1, 3),
        "requested_end": date(2024, 12, 31),
        "current_asset_pool_revision_id": parent.asset_pool_revision_id,
        "current_dependencies": parent.dependencies,
        "parent": parent,
        "parent_manifest": manifest,
        "trading_sessions": _sessions(2022, 2024),
        "usage_profile": "research_backtest",
        "impact_source": None,
    }
    first = plan_factor_impact(**kwargs)
    second = plan_factor_impact(**kwargs)

    assert first == second
    assert first.plan_fingerprint == second.plan_fingerprint
    assert len(first.plan_fingerprint) == 64


def _parent_fixture(
    *, years: tuple[int, ...]
) -> tuple[
    FactorDefinition,
    FactorSeriesIdentity,
    FactorSeriesRevision,
    FactorDatasetRevisionManifest,
]:
    registry = load_factor_registry()
    definition = next(
        item for item in registry.definitions if item.definition_id == "core.total_return.w5"
    )
    identity = FactorSeriesIdentity.build(
        usage_profile="research_backtest",
        universe_definition_id=uuid.uuid5(uuid.NAMESPACE_URL, "universe:incremental"),
        factor_definition_id=definition.definition_id,
        factor_definition_semantic_fingerprint=factor_definition_semantic_fingerprint(
            registry, definition
        ),
    )
    security_sid = str(uuid.uuid5(uuid.NAMESPACE_URL, "security:incremental"))
    partitions = tuple(
        FactorRevisionPartition(
            partition_key=(
                f"domain=factor_value_daily/year={year}/security_bucket=0000"
            ),
            domain="factor_value_daily",
            subject_identity="security_sid",
            year=year,
            subject_bucket=0,
            subject_keys=(security_sid,),
            definition_ids=(definition.definition_id,),
            payload_hash=sha256_hexdigest({"factor_partition_year": year}),
            relative_object_path=f"objects/{year}.parquet",
            row_count=250,
            byte_count=1_000,
            coverage_start=date(year, 1, 3),
            coverage_end=date(year, 12, 31 if year not in {2023} else 29),
            source_fingerprints_by_subject={
                security_sid: (sha256_hexdigest({"source_year": year}),)
            },
        )
        for year in years
    )
    dependencies = tuple(
        FactorDependency(
            role=role,
            dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, f"dataset:{role}:old"),
            revision_fingerprint=sha256_hexdigest({"dataset": f"{role}:old"}),
        )
        for role in ("calendar", "valuation_market")
    )
    manifest = FactorDatasetRevisionManifest(
        dataset_key="factor_value_daily",
        domain="factor_value_daily",
        subject_identity="security_sid",
        generation_fingerprint=sha256_hexdigest({"generation": "incremental-parent"}),
        schema_fingerprint=sha256_hexdigest({"schema": "factor_value_daily"}),
        cleaning_version_fingerprint=sha256_hexdigest({"cleaning": "v0.24"}),
        factor_registry_fingerprint=registry.fingerprint,
        usage_profile="research_backtest",
        asset_pool_revision_id=str(uuid.uuid5(uuid.NAMESPACE_URL, "pool:incremental")),
        data_binding_set_id=str(uuid.uuid5(uuid.NAMESPACE_URL, "bindings:incremental")),
        quality_gate_id=str(uuid.uuid5(uuid.NAMESPACE_URL, "gate:incremental")),
        input_dataset_revision_ids=tuple(
            sorted(str(item.dataset_revision_id) for item in dependencies)
        ),
        definition_bindings=(
            FactorDefinitionRevisionBinding(
                definition_id=definition.definition_id,
                expression_fingerprint=definition.expression_fingerprint,
                required_history_sessions=definition.history.required_history_sessions,
            ),
        ),
        materialization_start=partitions[0].coverage_start,
        materialization_end=partitions[-1].coverage_end,
        maximum_relative_history_requirement=definition.history.required_history_sessions,
        coverage_start=partitions[0].coverage_start,
        coverage_end=partitions[-1].coverage_end,
        row_count=sum(item.row_count for item in partitions),
        partitions=partitions,
    )
    parent = FactorSeriesRevision(
        factor_series_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "factor-revision:parent"),
        identity=identity,
        parent_factor_series_revision_id=None,
        asset_pool_revision_id=uuid.UUID(manifest.asset_pool_revision_id),
        data_binding_set_id=uuid.UUID(manifest.data_binding_set_id),
        quality_gate_id=uuid.UUID(manifest.quality_gate_id),
        factor_dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "factor-dataset:parent"),
        dependencies=dependencies,
        coverage_start=manifest.coverage_start,
        coverage_end=manifest.coverage_end,
        partition_payload_hashes=tuple(sorted(item.payload_hash for item in partitions)),
        lineage_fingerprint=sha256_hexdigest({"lineage": "parent"}),
        validation_fingerprint=sha256_hexdigest({"validation": "parent"}),
        revision_fingerprint=sha256_hexdigest({"revision": "parent"}),
        manifest_path=Path("parent.json"),
    )
    return definition, identity, parent, manifest


def _sessions(first_year: int, last_year: int) -> tuple[date, ...]:
    return tuple(
        item.date()
        for item in pd.bdate_range(f"{first_year}-01-01", f"{last_year}-12-31")
    )
