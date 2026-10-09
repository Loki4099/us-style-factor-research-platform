from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pytest

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolAssetState,
    AssetPoolDatasetBinding,
    ResolvedAssetPool,
)
from style_rotation.experiment.run_context import (
    ResolvedRunInputs,
    ResolvedRunWindow,
    RunContextError,
    RunContextRequest,
    RunContextService,
)
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.library_contracts import FactorRegistry
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
    load_factor_dataset,
)
from style_rotation.factor.revision import (
    FACTOR_SECURITY_BUCKET_COUNT,
    stable_factor_subject_buckets,
)
from style_rotation.factor.series import (
    MemoryFactorSeriesRepository,
    factor_definition_semantic_fingerprint,
    factor_dependency_roles,
)

ROOT = Path(__file__).resolve().parents[2]


class _Boundary:
    def __init__(self, pool: ResolvedAssetPool) -> None:
        self.pool = pool

    def resolve(self, **_kwargs: object) -> ResolvedAssetPool:
        return self.pool

    def load_dataset(self, *_args: object, **_kwargs: object) -> pd.DataFrame:
        raise AssertionError("unit fixture constructs the already-resolved input bundle")


class _Publisher:
    def __init__(self) -> None:
        self.manifests: list[object] = []

    def publish_dataset_revision(
        self,
        manifest: object,
        *,
        knowledge_cutoff_at: object,
        inputs: object,
    ) -> uuid.UUID:
        assert knowledge_cutoff_at == datetime(2026, 9, 3, tzinfo=UTC)
        assert len(inputs) >= 2  # type: ignore[arg-type]
        self.manifests.append(manifest)
        fingerprint = str(manifest.revision_fingerprint)
        return uuid.uuid5(uuid.NAMESPACE_URL, f"factor-revision:{fingerprint}")


def test_factor_materialization_is_long_form_bound_and_exactly_reused(tmp_path: Path) -> None:
    inputs = _inputs()
    publisher = _Publisher()
    service = FactorMaterializationService(publisher, factor_root=tmp_path / "factors")
    request = FactorMaterializationRequest(
        definition_ids=("core.total_return.w5",),
    )

    first = service.materialize(inputs, request)
    second = service.materialize(inputs, request)

    assert first.materialization_id == second.materialization_id
    assert first.reused is False
    assert second.reused is True
    assert second.evaluation_stats is None
    assert first.dataset_revision_ids == second.dataset_revision_ids
    assert first.context.factor_dataset_ids == first.dataset_revision_ids
    assert inputs.context.factor_dataset_ids == ()
    payload = load_factor_dataset(first, "factor_value_daily")
    assert list(payload.columns) == [
        "factor_definition_id",
        "security_sid",
        "session_date",
        "value",
        "missing_reason",
        "known_at",
    ]
    assert not payload.duplicated(["factor_definition_id", "security_sid", "session_date"]).any()
    assert (payload["value"].notna() ^ payload["missing_reason"].notna()).all()
    manifest = json.loads(first.dataset("factor_value_daily").manifest_path.read_text())
    serialized = json.dumps(manifest, sort_keys=True)
    assert "frequency" not in serialized
    assert "asset_type" not in FactorMaterializationRequest.__dataclass_fields__
    assert manifest["asset_pool_revision_id"] == str(inputs.context.asset_pool_revision_id)
    assert manifest["quality_gate_id"] == str(inputs.context.quality_gate_id)
    assert manifest["data_binding_set_id"] == str(inputs.context.data_binding_set_id)
    assert len(manifest["input_dataset_revision_ids"]) == 2
    assert (
        str(inputs.context.binding("benchmark_market").dataset_revision_id)
        not in manifest["input_dataset_revision_ids"]
    )
    assert all("security_bucket=" in item["partition_key"] for item in manifest["partitions"])


def test_request_a_then_a_plus_b_reuses_a_series_without_republishing_it(
    tmp_path: Path,
) -> None:
    publisher = _Publisher()
    service = FactorMaterializationService(publisher, factor_root=tmp_path / "factors")
    first = service.materialize(
        _inputs(),
        FactorMaterializationRequest(definition_ids=("core.total_return.w5",)),
    )
    combined = service.materialize(
        _inputs(),
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5", "core.total_return.w20")
        ),
    )

    first_a = first.dataset("factor_value_daily", definition_id="core.total_return.w5")
    combined_a = combined.dataset("factor_value_daily", definition_id="core.total_return.w5")
    assert first_a.factor_series_id == combined_a.factor_series_id
    assert first_a.factor_series_revision_id == combined_a.factor_series_revision_id
    assert first_a.dataset_revision_id == combined_a.dataset_revision_id
    assert len(publisher.manifests) == 2
    assert combined.reused is False


def test_fixed_subset_factor_series_cannot_be_reused_as_all_pool(
    tmp_path: Path,
) -> None:
    pool = _pool()
    all_pool_inputs = _inputs(pool=pool)
    selected_sid = all_pool_inputs.context.available_security_sids[0]
    subset_context = RunContextService(
        _Boundary(pool), project_root=ROOT, data_root=ROOT / "data"
    ).resolve(
        RunContextRequest(
            profile="research_backtest",
            activation_channel="research_fixture",
            window=_window(),
            factor_dataset_ids=(),
            asset_selection_mode="subset",
            selected_security_sids=(selected_sid,),
        )
    )
    subset_frames = {role: all_pool_inputs.frame(role) for role in all_pool_inputs.roles}
    subset_frames["valuation_market"] = subset_frames["valuation_market"].loc[
        subset_frames["valuation_market"]["security_sid"] == str(selected_sid)
    ]
    subset_inputs = ResolvedRunInputs(context=subset_context, frames=subset_frames)
    publisher = _Publisher()
    service = FactorMaterializationService(publisher, factor_root=tmp_path / "factors")
    request = FactorMaterializationRequest(definition_ids=("core.total_return.w5",))

    subset_result = service.materialize(subset_inputs, request)
    all_pool_result = service.materialize(all_pool_inputs, request)

    subset_dataset = subset_result.dataset("factor_value_daily")
    all_pool_dataset = all_pool_result.dataset("factor_value_daily")
    assert subset_dataset.factor_series_id != all_pool_dataset.factor_series_id
    assert subset_result.reused is False
    assert all_pool_result.reused is False
    assert load_factor_dataset(subset_result, "factor_value_daily")["security_sid"].nunique() == 1
    assert load_factor_dataset(all_pool_result, "factor_value_daily")["security_sid"].nunique() == 2
    assert len(publisher.manifests) == 2


def test_shorter_window_reads_a_compatible_long_series_without_recomputation(
    tmp_path: Path,
) -> None:
    publisher = _Publisher()
    service = FactorMaterializationService(publisher, factor_root=tmp_path / "factors")
    long_result = service.materialize(
        _inputs(),
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5",),
            materialization_start=date(2007, 1, 2),
            materialization_end=date(2007, 1, 10),
        ),
    )
    short_result = service.materialize(
        _inputs(),
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5",),
            materialization_start=date(2007, 1, 3),
            materialization_end=date(2007, 1, 8),
        ),
    )

    assert short_result.reused is True
    assert short_result.dataset_revision_ids == long_result.dataset_revision_ids
    assert len(publisher.manifests) == 1
    payload = load_factor_dataset(short_result, "factor_value_daily")
    assert payload["session_date"].min().date() == date(2007, 1, 3)
    assert payload["session_date"].max().date() == date(2007, 1, 8)


def test_short_cold_materialization_trims_runtime_history_without_changing_rows(
    tmp_path: Path,
) -> None:
    inputs = _inputs()
    full = FactorMaterializationService(_Publisher(), factor_root=tmp_path / "full").materialize(
        inputs,
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5",),
            materialization_start=date(2007, 1, 2),
            materialization_end=date(2007, 1, 10),
        ),
    )
    trimmed = FactorMaterializationService(
        _Publisher(), factor_root=tmp_path / "trimmed"
    ).materialize(
        inputs,
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5",),
            materialization_start=date(2007, 1, 8),
            materialization_end=date(2007, 1, 10),
        ),
    )

    expected = load_factor_dataset(full, "factor_value_daily")
    expected = expected.loc[
        pd.to_datetime(expected["session_date"]).dt.date >= date(2007, 1, 8)
    ].reset_index(drop=True)
    pd.testing.assert_frame_equal(load_factor_dataset(trimmed, "factor_value_daily"), expected)
    assert full.evaluation_stats is not None
    assert trimmed.evaluation_stats is not None
    assert trimmed.evaluation_stats.evaluated_rows < full.evaluation_stats.evaluated_rows


def test_factor_read_session_decodes_each_selected_parquet_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = FactorMaterializationService(
        _Publisher(), factor_root=tmp_path / "factors"
    ).materialize(
        _inputs(),
        FactorMaterializationRequest(definition_ids=("core.total_return.w5",)),
    )
    original = pd.read_parquet
    reads: list[Path] = []

    def counted(path: object, *args: object, **kwargs: object) -> pd.DataFrame:
        reads.append(Path(path))  # type: ignore[arg-type]
        return original(path, *args, **kwargs)

    monkeypatch.setattr(pd, "read_parquet", counted)
    first = load_factor_dataset(result, "factor_value_daily")
    first_read_count = len(reads)
    second = load_factor_dataset(result, "factor_value_daily")

    assert first_read_count == result.dataset("factor_value_daily").partition_count
    assert len(reads) == first_read_count
    pd.testing.assert_frame_equal(first, second)


def test_factor_security_buckets_do_not_move_when_request_population_changes() -> None:
    original = tuple(f"security-{index:04d}" for index in range(623))
    expanded = tuple(sorted((*original, "security-9999")))

    original_buckets = stable_factor_subject_buckets(original)
    expanded_buckets = stable_factor_subject_buckets(expanded)

    assert FACTOR_SECURITY_BUCKET_COUNT == 8
    assert {key: expanded_buckets[key] for key in original} == original_buckets


def test_old_bucket_parent_is_rebuilt_once_instead_of_mixing_partition_policies(
    tmp_path: Path,
) -> None:
    series = MemoryFactorSeriesRepository()
    root = tmp_path / "factors"
    first = FactorMaterializationService(
        _Publisher(),
        factor_root=root,
        security_bucket_count=1,
        series_repository=series,
    ).materialize(
        _inputs(),
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5",),
            materialization_start=date(2007, 1, 2),
            materialization_end=date(2007, 1, 5),
        ),
    )
    migrated = FactorMaterializationService(
        _Publisher(),
        factor_root=root,
        series_repository=series,
    ).materialize(
        _inputs(),
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5",),
            materialization_start=date(2007, 1, 2),
            materialization_end=date(2007, 1, 10),
        ),
    )

    assert first.dataset("factor_value_daily").partition_count == 1
    assert migrated.dataset("factor_value_daily").impact_mode == "full_rebuild"
    assert migrated.dataset("factor_value_daily").reused_partition_count == 0
    assert migrated.dataset("factor_value_daily").impact_plan_path is not None
    plan = json.loads(
        migrated.dataset("factor_value_daily").impact_plan_path.read_text(encoding="utf-8")
    )
    assert plan["reason_codes"] == ["physical_partition_policy_changed"]


def test_same_coverage_old_bucket_revision_is_migrated_then_reused(tmp_path: Path) -> None:
    series = MemoryFactorSeriesRepository()
    root = tmp_path / "factors"
    request = FactorMaterializationRequest(
        definition_ids=("core.total_return.w5",),
        materialization_start=date(2007, 1, 2),
        materialization_end=date(2007, 1, 5),
    )
    old = FactorMaterializationService(
        _Publisher(),
        factor_root=root,
        security_bucket_count=1,
        series_repository=series,
    ).materialize(_inputs(), request)
    service = FactorMaterializationService(
        _Publisher(),
        factor_root=root,
        series_repository=series,
    )

    migrated = service.materialize(_inputs(), request)
    reused = service.materialize(_inputs(), request)

    assert old.dataset("factor_value_daily").partition_count == 1
    assert migrated.dataset("factor_value_daily").factor_series_revision_id != (
        old.dataset("factor_value_daily").factor_series_revision_id
    )
    assert migrated.dataset("factor_value_daily").impact_mode == "full_rebuild"
    assert migrated.dataset("factor_value_daily").reused_partition_count == 0
    assert migrated.dataset("factor_value_daily").impact_plan_path is not None
    plan = json.loads(
        migrated.dataset("factor_value_daily").impact_plan_path.read_text(encoding="utf-8")
    )
    assert plan["reason_codes"] == ["physical_partition_policy_changed"]
    assert reused.dataset("factor_value_daily").factor_series_revision_id == (
        migrated.dataset("factor_value_daily").factor_series_revision_id
    )
    assert reused.dataset("factor_value_daily").impact_mode == "cache_reuse"


def test_coverage_extension_publishes_an_auditable_incremental_plan(tmp_path: Path) -> None:
    publisher = _Publisher()
    service = FactorMaterializationService(publisher, factor_root=tmp_path / "factors")
    first = service.materialize(
        _inputs(),
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5",),
            materialization_start=date(2007, 1, 2),
            materialization_end=date(2007, 1, 5),
        ),
    )
    extended = service.materialize(
        _inputs(),
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5",),
            materialization_start=date(2007, 1, 2),
            materialization_end=date(2007, 1, 10),
        ),
    )

    first_dataset = first.dataset("factor_value_daily")
    extended_dataset = extended.dataset("factor_value_daily")
    assert first_dataset.impact_mode == "full_rebuild"
    assert extended_dataset.impact_mode == "append"
    assert extended_dataset.recomputed_partition_count == extended_dataset.partition_count
    assert extended_dataset.reused_partition_count == 0
    assert extended_dataset.impact_plan_path is not None
    document = json.loads(extended_dataset.impact_plan_path.read_text(encoding="utf-8"))
    assert document["plan_fingerprint"] == extended_dataset.impact_plan_fingerprint
    assert document["parent_factor_series_revision_id"] == str(
        first_dataset.factor_series_revision_id
    )
    manifest = json.loads(extended_dataset.manifest_path.read_text(encoding="utf-8"))
    assert manifest["parent_revision_fingerprint"] == first_dataset.revision_fingerprint


def test_definition_semantics_and_dependencies_ignore_unrelated_registry_content() -> None:
    registry = load_factor_registry()
    definition = next(
        item for item in registry.definitions if item.definition_id == "core.total_return.w5"
    )
    unrelated = registry.definitions[-1].model_copy(update={"display_name": "unrelated-change"})
    changed = registry.model_copy(update={"definitions": (*registry.definitions[:-1], unrelated)})

    assert factor_definition_semantic_fingerprint(
        registry, definition
    ) == factor_definition_semantic_fingerprint(changed, definition)
    assert factor_dependency_roles(registry, definition) == (
        "calendar",
        "valuation_market",
    )


def test_failed_dataset_publication_never_advances_factor_head(tmp_path: Path) -> None:
    class _FailingPublisher:
        def publish_dataset_revision(self, *_args: object, **_kwargs: object) -> uuid.UUID:
            raise RuntimeError("injected-publication-failure")

    series = MemoryFactorSeriesRepository()
    service = FactorMaterializationService(
        _FailingPublisher(),
        factor_root=tmp_path / "factors",
        series_repository=series,
    )
    with pytest.raises(RuntimeError, match="injected-publication-failure"):
        service.materialize(
            _inputs(),
            FactorMaterializationRequest(definition_ids=("core.total_return.w5",)),
        )

    assert (
        series.head_revision_id(
            usage_profile="research_backtest",
            activation_channel="research_fixture",
            factor_definition_id="core.total_return.w5",
        )
        is None
    )


def test_internal_market_gap_resets_history_and_emits_declared_missing_reason(
    tmp_path: Path,
) -> None:
    inputs = _inputs(gap=True)
    result = FactorMaterializationService(
        _Publisher(), factor_root=tmp_path / "factors"
    ).materialize(
        inputs,
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5",),
            materialization_start=date(2007, 1, 2),
            materialization_end=date(2007, 1, 10),
        ),
    )
    payload = load_factor_dataset(result, "factor_value_daily")
    missing = payload.loc[payload["missing_reason"].notna()]
    assert "missing_input" in set(missing["missing_reason"])
    assert "insufficient_history" in set(missing["missing_reason"])


def test_security_panel_uses_eligibility_intervals_not_observed_price_bounds(
    tmp_path: Path,
) -> None:
    pool = _pool()
    delayed = replace(
        pool.asset_states[0],
        effective_from=date(2007, 1, 3),
        effective_to=date(2007, 1, 8),
    )
    pool = replace(pool, asset_states=(delayed, pool.asset_states[1]))
    inputs = _inputs(pool=pool)

    result = FactorMaterializationService(
        _Publisher(), factor_root=tmp_path / "factors"
    ).materialize(
        inputs,
        FactorMaterializationRequest(
            definition_ids=("core.total_return.w5",),
            materialization_start=date(2007, 1, 2),
            materialization_end=date(2007, 1, 10),
        ),
    )
    payload = load_factor_dataset(result, "factor_value_daily")
    selected = payload.loc[payload["security_sid"] == str(delayed.security_sid)]
    assert selected["session_date"].min().date() == date(2007, 1, 3)
    assert selected["session_date"].max().date() == date(2007, 1, 5)
    assert selected["value"].isna().all()
    assert set(selected["missing_reason"]) == {"insufficient_history"}


def test_unbound_context_source_fails_closed_instead_of_using_old_readers(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="factor_input_role_not_bound:implied_volatility"):
        FactorMaterializationService(_Publisher(), factor_root=tmp_path / "factors").materialize(
            _inputs(),
            FactorMaterializationRequest(
                definition_ids=("context.VIX_LOG_LEVEL",),
            ),
        )


def test_run_context_rejects_a_mixed_stock_and_etf_experiment() -> None:
    pool = _pool()
    etf = replace(pool.asset_states[1], instrument_family="etf")
    with pytest.raises(
        RunContextError,
        match=("market_execution_environment_requires_one_market_instrument_family_and_currency"),
    ):
        _inputs(pool=replace(pool, asset_states=(pool.asset_states[0], etf)))


def test_context_factor_is_stored_once_per_definition_and_session(tmp_path: Path) -> None:
    result = FactorMaterializationService(
        _Publisher(), factor_root=tmp_path / "factors"
    ).materialize(
        _inputs(),
        FactorMaterializationRequest(
            definition_ids=("context.SPY_RET_21",),
        ),
    )

    payload = load_factor_dataset(result, "factor_context_value_daily")
    assert "security_sid" not in payload.columns
    assert not payload.duplicated(["factor_definition_id", "session_date"]).any()
    assert result.dataset("factor_context_value_daily").row_count == len(payload)


def test_every_frozen_factor_definition_executes_in_one_shared_daily_runtime(
    tmp_path: Path,
) -> None:
    registry = load_factor_registry()
    definitions = tuple(item.definition_id for item in registry.definitions)
    service = FactorMaterializationService(_Publisher(), factor_root=tmp_path / "factors")
    inputs = _full_inputs()
    request = FactorMaterializationRequest(definition_ids=definitions)
    result = service.materialize(
        inputs,
        request,
    )
    reused = service.materialize(inputs, request)

    security = load_factor_dataset(result, "factor_value_daily")
    context = load_factor_dataset(result, "factor_context_value_daily")
    assert set(security["factor_definition_id"]) == {
        item.definition_id for item in registry.definitions if item.entity_axis == "security_panel"
    }
    assert set(context["factor_definition_id"]) == {
        item.definition_id for item in registry.definitions if item.entity_axis != "security_panel"
    }
    assert (security["value"].notna() ^ security["missing_reason"].notna()).all()
    assert (context["value"].notna() ^ context["missing_reason"].notna()).all()
    empty_security = set(
        security.groupby("factor_definition_id")["value"].count().loc[lambda item: item == 0].index
    )
    empty_context = set(
        context.groupby("factor_definition_id")["value"].count().loc[lambda item: item == 0].index
    )
    assert empty_security == set()
    assert empty_context == {"context.MKT_AVG_CORR63", "context.MKT_XS_DISP21"}
    assert result.evaluation_stats is not None
    assert result.evaluation_stats.cache_hits > 0
    assert reused.reused is True
    assert reused.evaluation_stats is None
    assert reused.dataset_revision_ids == result.dataset_revision_ids


def test_v025_risk_factors_materialize_per_security_and_reuse_existing_series_lane(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = FactorRegistry.model_validate_json(
        (ROOT / "v0.25/registries/factors.v0.25.0.json").read_text(encoding="utf-8")
    )
    monkeypatch.setattr(
        "style_rotation.factor.materialization.load_factor_registry",
        lambda: registry,
    )
    service = FactorMaterializationService(_Publisher(), factor_root=tmp_path / "factors")
    request = FactorMaterializationRequest(
        definition_ids=(
            "core.normalized_atr.w20",
            "core.realized_volatility.w126",
            "core.amihud_illiquidity.w20",
        )
    )
    inputs = _full_inputs()
    result = service.materialize(inputs, request)
    reused = service.materialize(inputs, request)
    values = load_factor_dataset(result, "factor_value_daily")
    assert set(values.factor_definition_id) == set(request.definition_ids)
    assert not values.duplicated(["factor_definition_id", "security_sid", "session_date"]).any()
    assert (values.value.notna() ^ values.missing_reason.notna()).all()
    assert values.groupby(["factor_definition_id", "security_sid"]).value.count().gt(0).all()
    assert len(result.datasets) == 3
    assert result.dataset_revision_ids == reused.dataset_revision_ids
    assert reused.reused and reused.evaluation_stats is None
    for dataset in result.datasets:
        manifest = json.loads(dataset.manifest_path.read_text(encoding="utf-8"))
        assert (
            str(inputs.context.binding("benchmark_market").dataset_revision_id)
            not in (manifest["input_dataset_revision_ids"])
        )


def _inputs(*, gap: bool = False, pool: ResolvedAssetPool | None = None) -> ResolvedRunInputs:
    pool = pool or _pool()
    context = RunContextService(
        _Boundary(pool), project_root=ROOT, data_root=ROOT / "data"
    ).resolve(
        RunContextRequest(
            profile="research_backtest",
            activation_channel="research_fixture",
            window=_window(),
            factor_dataset_ids=(),
        )
    )
    sessions = pd.bdate_range("2006-12-20", "2007-01-10")
    rows: list[dict[str, Any]] = []
    for security_offset, security_sid in enumerate(context.available_security_sids):
        for index, session in enumerate(sessions):
            if gap and security_offset == 0 and session == pd.Timestamp("2007-01-04"):
                continue
            rows.append(
                {
                    "security_sid": str(security_sid),
                    "session_date": session,
                    "close_adj": 100.0 + security_offset * 10 + index,
                    "adjustment_factor": 1.0,
                    "volume_provider_split_normalized": (
                        1_000_000.0 + security_offset * 1_000.0 + index * index
                    ),
                    "source_as_of_at": datetime(2026, 9, 3, tzinfo=UTC),
                }
            )
    valuation = pd.DataFrame(rows)
    calendar = pd.DataFrame(
        {
            "calendar_key": "XNYS",
            "session_date": sessions,
            "close_at_utc": pd.to_datetime(sessions).tz_localize("UTC") + pd.Timedelta(hours=21),
        }
    )
    benchmark = valuation.loc[
        valuation["security_sid"] == str(context.available_security_sids[0])
    ].copy()
    return ResolvedRunInputs(
        context=context,
        frames={
            "benchmark_market": benchmark,
            "calendar": calendar,
            "valuation_market": valuation,
        },
    )


def _full_inputs() -> ResolvedRunInputs:
    sessions = pd.bdate_range("2018-01-02", periods=1_400)
    pool = _pool()
    roles = (
        "benchmark_market",
        "calendar",
        "equal_weight_benchmark",
        "implied_volatility",
        "treasury_10y",
        "treasury_2y",
        "treasury_3mo",
        "valuation_market",
    )
    pool = replace(
        pool,
        coverage_start=sessions[0].date(),
        coverage_end=sessions[-1].date(),
        bindings=tuple(
            AssetPoolDatasetBinding(
                dataset_role=role,
                data_category=(
                    "trading_calendar_session"
                    if role == "calendar"
                    else "daily_reference_rate"
                    if role.startswith("treasury_")
                    else "daily_reference_market_series"
                    if role in {"equal_weight_benchmark", "implied_volatility"}
                    else "daily_ohlcv_market_bar"
                ),
                dataset_key=(
                    "calendar_session"
                    if role == "calendar"
                    else "reference_rate_daily"
                    if role.startswith("treasury_")
                    else "reference_market_daily"
                    if role in {"equal_weight_benchmark", "implied_volatility"}
                    else "market_daily_bar"
                ),
                dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, f"dataset:full:{role}"),
                revision_fingerprint=sha256_hexdigest({"full_role": role}),
                quality_assessment_id=uuid.uuid5(uuid.NAMESPACE_URL, f"quality:full:{role}"),
                coverage_start=sessions[0].date(),
                coverage_end=sessions[-1].date(),
            )
            for role in roles
        ),
        asset_states=tuple(
            replace(
                item,
                effective_from=sessions[0].date(),
                effective_to=None,
            )
            for item in pool.asset_states
        ),
    )
    window = ResolvedRunWindow(
        requested_start=sessions[1_265].date(),
        requested_end=sessions[-1].date(),
        input_history_start=sessions[0].date(),
        first_factor_ready_session=sessions[1_265].date(),
        first_model_prediction_session=sessions[1_265].date(),
        first_decision_session=sessions[1_266].date(),
        first_execution_session=sessions[1_267].date(),
        last_valid_decision_session=sessions[-2].date(),
        last_valid_execution_session=sessions[-1].date(),
        result_end_session=sessions[-1].date(),
    )
    context = RunContextService(
        _Boundary(pool), project_root=ROOT, data_root=ROOT / "data"
    ).resolve(
        RunContextRequest(
            profile="research_backtest",
            activation_channel="research_fixture",
            window=window,
            factor_dataset_ids=(),
            history_dataset_roles=tuple(sorted(roles)),
        )
    )
    ordinal = np.arange(len(sessions), dtype="float64")
    source_as_of = datetime(2026, 9, 3, tzinfo=UTC)
    valuation_rows: list[pd.DataFrame] = []
    for offset, security_sid in enumerate(context.available_security_sids):
        close = 80.0 + offset * 20.0 + ordinal * 0.03 + np.sin(ordinal / (13.0 + offset))
        valuation_rows.append(
            pd.DataFrame(
                {
                    "security_sid": str(security_sid),
                    "session_date": sessions,
                    "open_adj": close * 0.999,
                    "high_adj": close * 1.01,
                    "low_adj": close * 0.99,
                    "close_adj": close,
                    "adjustment_factor": 1.0,
                    "close_provider_split_normalized": close,
                    "volume_provider_split_normalized": (
                        1_000_000.0
                        + offset * 10_000.0
                        + ordinal * 5.0
                        + 100_000.0 * np.sin(ordinal / (7.3 + offset))
                    ),
                    "source_as_of_at": source_as_of,
                }
            )
        )
    spy_close = 100.0 + ordinal * 0.04 + np.sin(ordinal / 21.0)
    frames: dict[str, pd.DataFrame] = {
        "calendar": pd.DataFrame(
            {
                "calendar_key": "XNYS",
                "session_date": sessions,
                "close_at_utc": pd.to_datetime(sessions).tz_localize("UTC")
                + pd.Timedelta(hours=21),
            }
        ),
        "valuation_market": pd.concat(valuation_rows, ignore_index=True),
        "benchmark_market": pd.DataFrame(
            {
                "security_sid": str(uuid.uuid5(uuid.NAMESPACE_URL, "reference:SPY")),
                "session_date": sessions,
                "close_adj": spy_close,
                "close_provider_split_normalized": spy_close,
                "volume_provider_split_normalized": 5_000_000.0 + ordinal * 15.0,
                "source_as_of_at": source_as_of,
            }
        ),
        "equal_weight_benchmark": pd.DataFrame(
            {
                "security_sid": str(uuid.uuid5(uuid.NAMESPACE_URL, "reference:RSP")),
                "session_date": sessions,
                "close_adj": 90.0 + ordinal * 0.035 + np.sin(ordinal / 18.0),
                "source_as_of_at": source_as_of,
            }
        ),
        "implied_volatility": pd.DataFrame(
            {
                "series_key": "VIX",
                "session_date": sessions,
                "close_reference": 18.0 + 2.0 * np.sin(ordinal / 30.0),
                "source_as_of_at": source_as_of,
            }
        ),
    }
    for offset, role in enumerate(("treasury_10y", "treasury_2y", "treasury_3mo")):
        frames[role] = pd.DataFrame(
            {
                "series_key": role,
                "observation_date": sessions,
                "available_date": sessions,
                "known_at": source_as_of,
                "annual_rate_percent": 2.0 + offset * 0.25 + 0.1 * np.sin(ordinal / 45.0),
            }
        )
    return ResolvedRunInputs(context=context, frames=frames)


def _window() -> ResolvedRunWindow:
    return ResolvedRunWindow(
        requested_start=date(2007, 1, 2),
        requested_end=date(2007, 1, 10),
        input_history_start=date(2006, 12, 20),
        first_factor_ready_session=date(2007, 1, 2),
        first_model_prediction_session=date(2007, 1, 2),
        first_decision_session=date(2007, 1, 3),
        first_execution_session=date(2007, 1, 4),
        last_valid_decision_session=date(2007, 1, 9),
        last_valid_execution_session=date(2007, 1, 10),
        result_end_session=date(2007, 1, 10),
    )


def _pool() -> ResolvedAssetPool:
    security_sids = tuple(
        uuid.uuid5(uuid.NAMESPACE_URL, f"security:factor:{index}") for index in range(2)
    )
    bindings = tuple(
        AssetPoolDatasetBinding(
            dataset_role=role,
            data_category=(
                "trading_calendar_session" if role == "calendar" else "daily_ohlcv_market_bar"
            ),
            dataset_key="calendar_session" if role == "calendar" else "market_daily_bar",
            dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, f"dataset:{role}"),
            revision_fingerprint=sha256_hexdigest({"role": role}),
            quality_assessment_id=uuid.uuid5(uuid.NAMESPACE_URL, f"quality:{role}"),
            coverage_start=date(2005, 1, 3),
            coverage_end=date(2026, 9, 3),
        )
        for role in ("benchmark_market", "calendar", "valuation_market")
    )
    asset_states = tuple(
        AssetPoolAssetState(
            security_sid=security_sid,
            listing_sid=uuid.uuid5(uuid.NAMESPACE_URL, f"listing:{security_sid}"),
            security_key=f"fixture-{index}",
            name=f"Fixture {index}",
            market_key="US",
            instrument_family="stock",
            venue_mic="XNYS",
            currency="USD",
            calendar_key="XNYS",
            effective_from=date(2005, 1, 3),
            effective_to=None,
            observed_at=None,
            data_admitted=True,
            reason_codes=(),
        )
        for index, security_sid in enumerate(security_sids)
    )
    return ResolvedAssetPool(
        asset_pool_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "asset-pool:factor"),
        profile="research_backtest",
        activation_channel="research_fixture",
        head_generation=1,
        universe_definition_id=uuid.uuid5(uuid.NAMESPACE_URL, "universe:factor"),
        universe_key="sp500_historical_free_research",
        membership_mode="reconstructed",
        membership_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "membership:factor"),
        data_binding_set_id=uuid.uuid5(uuid.NAMESPACE_URL, "bindings:factor"),
        quality_gate_id=uuid.uuid5(uuid.NAMESPACE_URL, "gate:factor"),
        knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
        coverage_start=date(2005, 1, 3),
        coverage_end=date(2026, 9, 3),
        release_fingerprint=sha256_hexdigest({"asset_pool": "factor"}),
        bindings=bindings,
        asset_states=asset_states,
    )


def test_unified_valuation_rebuilds_factor_cache_with_actual_source_lineage(tmp_path):
    from dataclasses import asdict

    from style_rotation.data.security_history import SecurityHistoryReference
    from style_rotation.data.unified import AssetDataReference

    legacy = _inputs()
    publisher = _Publisher()
    service = FactorMaterializationService(publisher, factor_root=tmp_path / "factors")
    request = FactorMaterializationRequest(definition_ids=("core.total_return.w5",))
    original = service.materialize(legacy, request)

    def unified(generation):
        refs = tuple(
            SecurityHistoryReference(
                state.security_sid,
                legacy.context.window.result_end_session,
                legacy.context.knowledge_cutoff_at,
                (
                    AssetDataReference(
                        state.security_sid,
                        state.listing_sid,
                        "market_daily_bar",
                        uuid.UUID(int=generation),
                        str(generation) * 64,
                        legacy.context.knowledge_cutoff_at,
                    ),
                ),
                (),
            )
            for state in legacy.context.security_asset_states
        )
        identity = {
            **legacy.context.identity_document(),
            "schema": "migratory_bird.resolved_run_context.v4",
            "unified_valuation": tuple(asdict(r) for r in refs),
        }
        context = replace(
            legacy.context, unified_valuation=refs, run_context_id=sha256_hexdigest(identity)
        )
        frames = {role: legacy.frame(role) for role in legacy.roles}
        if generation == 2:
            values = frames["valuation_market"]
            values.loc[values.session_date == values.session_date.max(), "close_adj"] *= 1.5
        return ResolvedRunInputs(context=context, frames=frames)

    first = service.materialize(unified(1), request)
    repeated = service.materialize(unified(1), request)
    corrected = service.materialize(unified(2), request)
    assert first.materialization_id != original.materialization_id
    assert not first.reused and repeated.reused and not corrected.reused
    assert corrected.materialization_id != first.materialization_id
    assert len(publisher.manifests) == 3
    for generation, result in ((1, first), (2, corrected)):
        manifest = json.loads(result.dataset("factor_value_daily").manifest_path.read_text())
        assert str(uuid.UUID(int=generation)) in manifest["input_dataset_revision_ids"]
        assert (
            str(legacy.context.binding("valuation_market").dataset_revision_id)
            not in manifest["input_dataset_revision_ids"]
        )
    left = load_factor_dataset(first, "factor_value_daily")
    right = load_factor_dataset(corrected, "factor_value_daily")
    assert not left["value"].equals(right["value"])
