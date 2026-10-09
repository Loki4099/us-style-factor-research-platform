from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import (
    AssetPoolAssetState,
    AssetPoolDatasetBinding,
    AssetPoolProfile,
    AssetPoolValuationViews,
    ResolvedAssetPool,
)
from style_rotation.experiment.run_context import (
    ResolvedRunInputs,
    ResolvedRunWindow,
    RunContextError,
    RunContextRequest,
    RunContextService,
)

pytestmark = pytest.mark.usefixtures("frozen_v024_runtime")

ROOT = Path(__file__).resolve().parents[2]


class FakeAssetPoolBoundary:
    def __init__(
        self,
        pool: ResolvedAssetPool,
        *,
        repinned_pool: ResolvedAssetPool | None = None,
    ) -> None:
        self.pool = pool
        self.repinned_pool = repinned_pool
        self.resolve_calls: list[tuple[AssetPoolProfile, str, uuid.UUID | None]] = []
        self.load_calls: list[
            tuple[
                uuid.UUID,
                str,
                Path,
                bool,
                date | None,
                date | None,
                str | None,
                str | None,
            ]
        ] = []

    def resolve(
        self,
        *,
        profile: AssetPoolProfile,
        activation_channel: str,
        asset_pool_revision_id: uuid.UUID | None = None,
    ) -> ResolvedAssetPool:
        self.resolve_calls.append((profile, activation_channel, asset_pool_revision_id))
        if asset_pool_revision_id is not None and self.repinned_pool is not None:
            return self.repinned_pool
        return self.pool

    def load_dataset(
        self,
        pool: ResolvedAssetPool,
        *,
        role: str,
        data_root: Path,
        enforce_asset_state: bool = True,
        start: date | None = None,
        end: date | None = None,
        columns: tuple[str, ...] | None = None,
        reference_security_key: str | None = None,
        dataset_subject_key: str | None = None,
    ) -> pd.DataFrame:
        del columns
        self.load_calls.append(
            (
                pool.asset_pool_revision_id,
                role,
                data_root,
                enforce_asset_state,
                start,
                end,
                reference_security_key,
                dataset_subject_key,
            )
        )
        common = {
            "session_date": pd.to_datetime(
                ["2006-12-28", "2006-12-29", "2007-01-03", "2007-01-05", "2007-01-08"]
            )
        }
        if role == "calendar":
            calendar_key = pool.asset_states[0].calendar_key
            return pd.DataFrame({**common, "calendar_key": [calendar_key] * 5})
        return pd.DataFrame(
            {
                **common,
                "security_sid": [str(pool.asset_states[0].security_sid)] * 5,
                "close_adj": [99.0, 100.0, 101.0, 102.0, 103.0],
            }
        )

    def load_valuation_views(
        self,
        pool: ResolvedAssetPool,
        *,
        data_root: Path,
        start: date | None = None,
        end: date | None = None,
        columns: tuple[str, ...] | None = None,
    ) -> AssetPoolValuationViews:
        del start, end, columns
        frame = self.load_dataset(
            pool,
            role="valuation_market",
            data_root=data_root,
            enforce_asset_state=False,
        )
        return AssetPoolValuationViews(population=frame, execution=frame)


def test_resolved_run_context_is_exact_deterministic_and_frequency_independent(
    tmp_path: Path,
) -> None:
    boundary = FakeAssetPoolBoundary(_pool())
    service = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    first = service.resolve(_request())
    second = service.resolve(_request())

    assert first.run_context_id == second.run_context_id
    assert first.run_context_id == sha256_hexdigest(first.identity_document())
    assert first.release_key == "MigratoryBird-v0.24"
    assert first.contract_version == "0.24.0"
    assert first.market_execution_environment_key == "us_sp500_stock_v1"
    assert first.universe_key == boundary.pool.universe_key
    assert first.asset_pool_revision_id == boundary.pool.asset_pool_revision_id
    assert first.quality_gate_id == boundary.pool.quality_gate_id
    assert first.calendar_revision_id == boundary.pool.binding("calendar").dataset_revision_id
    assert tuple(item.security_sid for item in first.security_asset_states) == (
        boundary.pool.asset_states[0].security_sid,
    )
    assert (
        first.security_asset_states[0].effective_from
        == boundary.pool.asset_states[0].effective_from
    )
    assert {item.dataset_role for item in first.dataset_bindings} == {
        "benchmark_market",
        "calendar",
        "valuation_market",
    }
    assert first.history_dataset_roles == ("calendar", "valuation_market")
    assert first.result_dataset_roles == (
        "benchmark_market",
        "calendar",
        "valuation_market",
    )
    assert first.factor_dataset_ids == tuple(sorted(_request().factor_dataset_ids, key=str))
    serialized = json.dumps(first.identity_document(), default=str, sort_keys=True)
    assert "frequency" not in serialized
    assert "schedule" not in serialized
    assert "evaluation_cohort" not in serialized
    assert "frequency" not in RunContextRequest.__dataclass_fields__
    assert "market_execution_environment_key" not in RunContextRequest.__dataclass_fields__
    assert boundary.load_calls == []


def test_run_context_selects_cn_environment_only_from_asset_runtime_identity(
    tmp_path: Path,
) -> None:
    base = _pool()
    cn_pool = replace(
        base,
        activation_channel="research_cn_domestic_equity_etf",
        universe_key="cn_domestic_equity_etf_research",
        asset_states=(
            replace(
                base.asset_states[0],
                security_key="cn:xshg:510300",
                market_key="CN",
                instrument_family="etf",
                venue_mic="XSHG",
                currency="CNY",
                calendar_key="XSHG",
            ),
        ),
    )
    boundary = FakeAssetPoolBoundary(cn_pool)
    service = RunContextService(
        boundary,
        project_root=ROOT,
        data_root=tmp_path,
    )
    context = service.resolve(
        replace(
            _request(),
            activation_channel="research_cn_domestic_equity_etf",
        )
    )

    assert context.market_execution_environment_key == "cn_domestic_equity_etf_v1"
    assert context.market_keys == ("CN",)
    assert context.instrument_families == ("etf",)
    assert context.currencies == ("CNY",)
    assert context.calendar_keys == ("XSHG",)

    inputs = service.load_required_inputs(context)

    assert inputs.context.market_execution_environment_key == ("cn_domestic_equity_etf_v1")
    benchmark_call = next(item for item in boundary.load_calls if item[1] == "benchmark_market")
    assert benchmark_call[6] == "cn:xshg:510300"
    assert benchmark_call[7] is None


def test_required_inputs_are_repinned_and_loaded_only_through_asset_pool(
    tmp_path: Path,
) -> None:
    boundary = FakeAssetPoolBoundary(_pool())
    service = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    context = service.resolve(_request())

    inputs = service.load_required_inputs(context)

    assert isinstance(inputs, ResolvedRunInputs)
    assert inputs.context is context
    assert inputs.roles == ("benchmark_market", "calendar", "valuation_market")
    assert boundary.resolve_calls[-1] == (
        context.profile,
        context.activation_channel,
        context.asset_pool_revision_id,
    )
    assert {item[1] for item in boundary.load_calls} == set(inputs.roles)
    assert all(item[2] == tmp_path.resolve() for item in boundary.load_calls)
    assert next(item for item in boundary.load_calls if item[1] == "valuation_market")[3] is False
    assert all(item[3] for item in boundary.load_calls if item[1] != "valuation_market")
    valuation = inputs.frame("valuation_market")
    assert valuation["session_date"].dt.date.tolist() == [
        date(2006, 12, 29),
        date(2007, 1, 3),
        date(2007, 1, 5),
    ]
    valuation.loc[:, "close_adj"] = 0.0
    assert inputs.frame("valuation_market")["close_adj"].tolist() == [100.0, 101.0, 102.0]
    execution = inputs.execution_market()
    execution.loc[:, "close_adj"] = 0.0
    assert inputs.execution_market()["close_adj"].tolist() == [100.0, 101.0, 102.0]
    with pytest.raises(RunContextError, match="role_not_loaded"):
        inputs.frame("not_bound")


def test_exact_run_inputs_are_reused_until_explicit_session_eviction(tmp_path: Path) -> None:
    boundary = FakeAssetPoolBoundary(_pool())
    service = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    context = service.resolve(_request())
    cold_progress: list[tuple[int, int]] = []
    cold = service.load_required_inputs_with_diagnostic(
        context,
        on_progress=lambda completed, total: cold_progress.append((completed, total)),
    )
    calls_after_cold = len(boundary.load_calls)
    warm_progress: list[tuple[int, int]] = []
    warm = service.load_required_inputs_with_diagnostic(
        context,
        on_progress=lambda completed, total: warm_progress.append((completed, total)),
    )

    assert cold.diagnostic.reused is False
    assert warm.diagnostic.reused is True
    assert warm.inputs is cold.inputs
    assert cold_progress == [(1, 3), (2, 3), (3, 3)]
    assert warm_progress == [(3, 3)]
    assert len(boundary.load_calls) == calls_after_cold
    assert service.evict_required_inputs(context.run_context_id) is True
    assert service.evict_required_inputs(context.run_context_id) is False

    reloaded = service.load_required_inputs_with_diagnostic(context)
    assert reloaded.diagnostic.reused is False
    assert len(boundary.load_calls) == calls_after_cold
    assert service._role_cache.hits == 3


def test_repin_rejects_any_asset_pool_identity_or_gate_drift(tmp_path: Path) -> None:
    original = _pool()
    drifted = replace(original, quality_gate_id=uuid.uuid4())
    boundary = FakeAssetPoolBoundary(original, repinned_pool=drifted)
    service = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    context = service.resolve(_request())

    with pytest.raises(RunContextError, match="quality_gate_id"):
        service.load_required_inputs(context)

    assert boundary.load_calls == []


def test_subset_run_context_filters_asset_states_and_market_rows(tmp_path: Path) -> None:
    pool = _pool()
    second_sid = uuid.uuid5(uuid.NAMESPACE_URL, "security:second-fixture")
    second_state = replace(
        pool.asset_states[0],
        security_sid=second_sid,
        listing_sid=uuid.uuid5(uuid.NAMESPACE_URL, "listing:second-fixture"),
        security_key="second-fixture",
        name="Second Fixture Security",
    )
    pool = replace(pool, asset_states=(*pool.asset_states, second_state))
    selected_sid = pool.asset_states[0].security_sid
    boundary = FakeAssetPoolBoundary(pool)
    service = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)

    context = service.resolve(
        replace(
            _request(),
            asset_selection_mode="subset",
            selected_security_sids=(selected_sid,),
        )
    )
    inputs = service.load_required_inputs(context)

    assert context.asset_selection_mode == "subset"
    assert context.available_security_sids == (selected_sid,)
    assert {item.security_sid for item in context.security_asset_states} == {selected_sid}
    assert set(inputs.frame("valuation_market")["security_sid"]) == {str(selected_sid)}


def test_subset_run_context_rejects_an_unknown_security(tmp_path: Path) -> None:
    service = RunContextService(
        FakeAssetPoolBoundary(_pool()),
        project_root=ROOT,
        data_root=tmp_path,
    )

    with pytest.raises(RunContextError, match="subset_escapes_asset_pool"):
        service.resolve(
            replace(
                _request(),
                asset_selection_mode="subset",
                selected_security_sids=(uuid.uuid4(),),
            )
        )


def test_resolution_fails_closed_for_incomplete_or_out_of_range_inputs(
    tmp_path: Path,
) -> None:
    pool = _pool()
    service = RunContextService(
        FakeAssetPoolBoundary(pool),
        project_root=ROOT,
        data_root=tmp_path,
    )
    pre_factor = service.resolve(replace(_request(), factor_dataset_ids=()))
    assert pre_factor.factor_dataset_ids == ()
    factor_id = uuid.uuid4()
    bound = pre_factor.bind_factor_dataset_ids((factor_id,))
    assert bound.factor_dataset_ids == (factor_id,)
    assert bound.run_context_id != pre_factor.run_context_id
    with pytest.raises(RunContextError, match="is_invalid"):
        pre_factor.bind_factor_dataset_ids(())
    with pytest.raises(RunContextError, match="duplicated"):
        service.resolve(replace(_request(), factor_dataset_ids=(factor_id, factor_id)))
    with pytest.raises(RunContextError, match="exceeds_asset_pool_coverage"):
        service.resolve(
            replace(
                _request(),
                window=replace(_window(), input_history_start=date(2004, 12, 31)),
            )
        )
    early_ready = replace(
        _window(),
        first_factor_ready_session=date(2007, 1, 2),
        first_model_prediction_session=date(2007, 1, 2),
    )
    assert early_ready.first_factor_ready_session < early_ready.requested_start
    with pytest.raises(RunContextError, match="execution_does_not_follow_decision"):
        replace(_window(), first_execution_session=date(2007, 1, 4))
    missing_calendar = replace(
        pool,
        bindings=tuple(item for item in pool.bindings if item.dataset_role != "calendar"),
    )
    with pytest.raises(RunContextError, match="calendar"):
        RunContextService(
            FakeAssetPoolBoundary(missing_calendar),
            project_root=ROOT,
            data_root=tmp_path,
        ).resolve(_request())


def test_dataset_roles_use_distinct_history_and_result_coverage_boundaries(
    tmp_path: Path,
) -> None:
    pool = _pool()
    requested_start = _window().requested_start
    delayed_benchmark = replace(
        pool.binding("benchmark_market"),
        coverage_start=requested_start,
    )
    treasury = AssetPoolDatasetBinding(
        dataset_role="treasury_3mo",
        data_category="rate_observation",
        dataset_key="reference_rate_observation",
        dataset_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "dataset:treasury_3mo"),
        revision_fingerprint=sha256_hexdigest({"role": "treasury_3mo"}),
        quality_assessment_id=uuid.uuid5(uuid.NAMESPACE_URL, "quality:treasury_3mo"),
        coverage_start=pool.coverage_start,
        coverage_end=pool.coverage_end,
    )
    pool = replace(
        pool,
        bindings=tuple(
            delayed_benchmark if item.dataset_role == "benchmark_market" else item
            for item in pool.bindings
        )
        + (treasury,),
    )
    boundary = FakeAssetPoolBoundary(pool)
    service = RunContextService(
        boundary,
        project_root=ROOT,
        data_root=tmp_path,
    )

    context = service.resolve(
        replace(
            _request(),
            result_dataset_roles=(
                "benchmark_market",
                "calendar",
                "treasury_3mo",
                "valuation_market",
            ),
        )
    )
    inputs = service.load_required_inputs(context)

    assert inputs.frame("benchmark_market")["session_date"].dt.date.min() == requested_start
    assert inputs.frame("calendar")["session_date"].dt.date.min() == date(2006, 12, 29)
    read_starts = {item[1]: item[4] for item in boundary.load_calls}
    assert read_starts["benchmark_market"] == requested_start
    assert read_starts["calendar"] == date(2006, 12, 29)
    assert read_starts["treasury_3mo"] == pool.coverage_start
    selectors = {item[1]: item[6:] for item in boundary.load_calls}
    assert selectors["benchmark_market"] == ("v024:spy", None)
    assert selectors["treasury_3mo"] == (None, "dgs3mo_daily")
    with pytest.raises(RunContextError, match="benchmark_market"):
        service.resolve(
            replace(
                _request(),
                history_dataset_roles=(
                    "benchmark_market",
                    "calendar",
                    "valuation_market",
                ),
            )
        )

    too_late = replace(delayed_benchmark, coverage_start=date(2007, 1, 4))
    late_pool = replace(
        pool,
        bindings=tuple(
            too_late if item.dataset_role == "benchmark_market" else item for item in pool.bindings
        ),
    )
    with pytest.raises(RunContextError, match="benchmark_market"):
        RunContextService(
            FakeAssetPoolBoundary(late_pool),
            project_root=ROOT,
            data_root=tmp_path,
        ).resolve(_request())


def test_run_context_boundary_has_no_physical_data_or_legacy_runtime_escape() -> None:
    source = (ROOT / "src/style_rotation/experiment/run_context.py").read_text(encoding="utf-8")

    assert "from style_rotation.data.asset_pool import" in source
    assert "sqlalchemy" not in source
    assert "data.daily_bar" not in source
    assert "data.dataset_publication" not in source
    assert "v0.21" not in source
    assert "v0.22" not in source
    assert "v0.23" not in source


def _request() -> RunContextRequest:
    return RunContextRequest(
        profile="research_backtest",
        activation_channel="research_us_stock_sp500_historical",
        window=_window(),
        factor_dataset_ids=(
            uuid.uuid5(uuid.NAMESPACE_URL, "factor-dataset:momentum"),
            uuid.uuid5(uuid.NAMESPACE_URL, "factor-dataset:trend"),
        ),
    )


def _window() -> ResolvedRunWindow:
    return ResolvedRunWindow(
        requested_start=date(2007, 1, 3),
        requested_end=date(2007, 1, 5),
        input_history_start=date(2006, 12, 29),
        first_factor_ready_session=date(2007, 1, 3),
        first_model_prediction_session=date(2007, 1, 3),
        first_decision_session=date(2007, 1, 4),
        first_execution_session=date(2007, 1, 5),
        last_valid_decision_session=date(2007, 1, 4),
        last_valid_execution_session=date(2007, 1, 5),
        result_end_session=date(2007, 1, 5),
    )


def _pool() -> ResolvedAssetPool:
    security_sid = uuid.uuid5(uuid.NAMESPACE_URL, "security:fixture")
    listing_sid = uuid.uuid5(uuid.NAMESPACE_URL, "listing:fixture")
    start = date(2005, 1, 3)
    end = date(2026, 9, 3)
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
            coverage_start=start,
            coverage_end=end,
        )
        for role in ("valuation_market", "calendar", "benchmark_market")
    )
    return ResolvedAssetPool(
        asset_pool_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "asset-pool:fixture"),
        profile="research_backtest",
        activation_channel="research_us_stock_sp500_historical",
        head_generation=7,
        universe_definition_id=uuid.uuid5(uuid.NAMESPACE_URL, "universe:fixture"),
        universe_key="sp500_historical_free_research",
        membership_mode="reconstructed",
        membership_revision_id=uuid.uuid5(uuid.NAMESPACE_URL, "membership:fixture"),
        data_binding_set_id=uuid.uuid5(uuid.NAMESPACE_URL, "bindings:fixture"),
        quality_gate_id=uuid.uuid5(uuid.NAMESPACE_URL, "gate:fixture"),
        knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
        coverage_start=start,
        coverage_end=end,
        release_fingerprint=sha256_hexdigest({"asset_pool": "fixture"}),
        bindings=bindings,
        asset_states=(
            AssetPoolAssetState(
                security_sid=security_sid,
                listing_sid=listing_sid,
                security_key="fixture",
                name="Fixture Security",
                market_key="US",
                instrument_family="stock",
                venue_mic="XNYS",
                currency="USD",
                calendar_key="XNYS",
                effective_from=start,
                effective_to=None,
                observed_at=None,
                data_admitted=True,
                reason_codes=(),
            ),
        ),
    )


class FakeUnifiedAssets:
    def __init__(self, boundary):
        self.boundary = boundary
        self.generation = 1
        self.read_revisions = []

    def _candidate(self):
        pass

    def security_reference(self, sid, *, as_of, known_at):
        from style_rotation.data.security_history import SecurityHistoryReference
        from style_rotation.data.unified import AssetDataReference

        part = AssetDataReference(
            sid,
            self.boundary.pool.asset_states[0].listing_sid,
            "market_daily_bar",
            uuid.UUID(int=self.generation),
            str(self.generation) * 64,
            datetime(2026, 9, 3, tzinfo=UTC),
        )
        return SecurityHistoryReference(sid, as_of, known_at, (part,), ())

    def read_security(self, reference):
        self.read_revisions.append(reference.parts[0].dataset_revision_id)
        return pd.DataFrame(
            {
                "session_date": pd.to_datetime(["2006-12-29", "2007-01-03", "2007-01-05"]),
                "security_sid": [str(reference.security_sid)] * 3,
                "close_adj": [201.0, 202.0, 203.0],
            }
        )


def test_unified_context_pins_prices_and_preserves_legacy_replay(tmp_path):
    from style_rotation.factor.materialization import _factor_series_semantic_fingerprint

    boundary = FakeAssetPoolBoundary(_pool())
    assets = FakeUnifiedAssets(boundary)
    service = RunContextService(
        boundary, project_root=ROOT, data_root=tmp_path, unified_assets=assets
    )
    legacy = service.resolve(_request())
    first = service.resolve_unified(_request(), known_at=datetime(2026, 9, 4, tzinfo=UTC))
    repeated = service.resolve_unified(_request(), known_at=datetime(2026, 9, 5, tzinfo=UTC))
    assert first.run_context_id == repeated.run_context_id
    assert "unified_valuation" not in legacy.identity_document()
    assert first.run_context_id != legacy.run_context_id
    assert (
        first.bind_factor_dataset_ids((uuid.UUID(int=90),)).unified_valuation
        == first.unified_valuation
    )
    service.require_current_unified_inputs(first)
    assets.generation = 2
    with pytest.raises(RunContextError, match="unified_inputs_changed_recompile"):
        service.require_current_unified_inputs(first)
    newer = service.resolve_unified(_request(), known_at=datetime(2026, 9, 6, tzinfo=UTC))
    assert newer.run_context_id != first.run_context_id
    from types import SimpleNamespace

    from style_rotation.model.runtime import _training_context_identity

    def target_identity(context):
        return _training_context_identity(
            context=context,
            signals=SimpleNamespace(dataset_id=uuid.UUID(int=80), source_factor_dataset_ids=()),
            request=SimpleNamespace(model_member_id="test", target_key="future_return"),
            sessions=(date(2007, 1, 3), date(2007, 1, 5)),
            feature_schema_id="test",
            population_policy_id="test",
        )

    old_target, new_target = target_identity(first), target_identity(newer)
    assert str(uuid.UUID(int=1)) in old_target["input_revision_ids"]
    assert str(uuid.UUID(int=2)) in new_target["input_revision_ids"]
    assert (
        old_target["target_outcome_evidence_fingerprints"]
        != new_target["target_outcome_evidence_fingerprints"]
    )
    assert _factor_series_semantic_fingerprint(
        first, "a" * 64
    ) != _factor_series_semantic_fingerprint(newer, "a" * 64)
    loaded = service.load_required_inputs(first)
    assert assets.read_revisions == [uuid.UUID(int=1)]
    assert loaded.frame("valuation_market").close_adj.tolist() == [201.0, 202.0, 203.0]
    assert not any(call[1] == "valuation_market" for call in boundary.load_calls)
    assert first.valuation_source_revisions == ((uuid.UUID(int=1), "1" * 64),)
    service.load_required_inputs(legacy)
    assert any(call[1] == "valuation_market" for call in boundary.load_calls)
    # An executor without the admitted reader cannot silently fall back.
    with pytest.raises(RunContextError, match="unified_asset_reader_not_configured"):
        RunContextService(boundary, project_root=ROOT, data_root=tmp_path).load_required_inputs(
            first
        )


def test_unified_missing_asset_is_not_replaced_with_legacy_price(tmp_path, monkeypatch):
    boundary = FakeAssetPoolBoundary(_pool())
    assets = FakeUnifiedAssets(boundary)

    def missing(*args, **kwargs):
        raise LookupError("security_history_missing")

    monkeypatch.setattr(assets, "security_reference", missing)
    service = RunContextService(
        boundary, project_root=ROOT, data_root=tmp_path, unified_assets=assets
    )
    with pytest.raises(LookupError, match="security_history_missing"):
        service.resolve_unified(_request(), known_at=datetime(2026, 9, 4, tzinfo=UTC))
    assert boundary.load_calls == []


def test_qualified_context_uses_frozen_status_without_truncating_execution(tmp_path, monkeypatch):
    from style_rotation.data.asset_availability import AssetStatusInterval, AssetStatusReference
    from style_rotation.data.investment_scope import InvestmentScope
    from style_rotation.experiment.unified_eligibility import resolve_investment_eligibility

    boundary = FakeAssetPoolBoundary(_pool())
    assets = FakeUnifiedAssets(boundary)
    sid = boundary.pool.asset_states[0].security_sid
    original_read = assets.read_security
    monkeypatch.setattr(
        assets,
        "read_security",
        lambda ref: original_read(ref).assign(close_as_traded=lambda f: f.close_adj),
    )
    status = AssetStatusReference(
        sid,
        "fixture",
        uuid.UUID(int=7),
        "a" * 64,
        datetime(2026, 9, 3, tzinfo=UTC),
        (
            AssetStatusInterval(
                date(2006, 12, 29), date(2007, 1, 5), True, True, True, False, None, ()
            ),
            AssetStatusInterval(
                date(2007, 1, 5),
                date(2007, 1, 6),
                False,
                False,
                False,
                True,
                None,
                ("research_data_quarantine",),
            ),
        ),
    )
    monkeypatch.setattr(assets, "status_reference", lambda _: status, raising=False)
    sessions = (date(2006, 12, 29), date(2007, 1, 3), date(2007, 1, 4), date(2007, 1, 5))
    selection = InvestmentScope("manual_members", security_sids=(sid,)).timeline(
        None, start=sessions[0], end=sessions[-1]
    )
    known = datetime(2026, 9, 4, tzinfo=UTC)
    investment = resolve_investment_eligibility(
        assets,
        selection,
        known_at=known,
        sessions=sessions,
        factor_history_sessions=0,
        model_readiness_sessions=0,
    )
    service = RunContextService(
        boundary, project_root=ROOT, data_root=tmp_path, unified_assets=assets
    )
    context = service.resolve_qualified_unified(_request(), investment=investment, known_at=known)
    assert context.identity_document()["schema"].endswith("v5")
    assert context.bind_factor_dataset_ids((uuid.UUID(int=99),)).unified_investment == investment
    service.require_current_unified_inputs(context)
    monkeypatch.setattr(assets, "status_reference", lambda _: None)
    with pytest.raises(RunContextError, match="status_changed_recompile"):
        service.require_current_unified_inputs(context)

    def forbidden(*args, **kwargs):
        raise AssertionError("replay must not resolve heads")

    monkeypatch.setattr(assets, "security_reference", forbidden)
    monkeypatch.setattr(assets, "status_reference", forbidden)
    loaded = service.load_required_inputs(context)
    assert loaded.frame("valuation_market").session_date.max().date() == date(2007, 1, 3)
    assert loaded.execution_market().session_date.max().date() == date(2007, 1, 5)
