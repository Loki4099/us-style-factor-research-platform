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
    AssetPoolDatasetBinding,
    AssetPoolEligibility,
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
        self.load_calls: list[tuple[uuid.UUID, str, Path, bool]] = []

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
        enforce_eligibility: bool = True,
        start: date | None = None,
        end: date | None = None,
        columns: tuple[str, ...] | None = None,
    ) -> pd.DataFrame:
        del start, end, columns
        self.load_calls.append((pool.asset_pool_revision_id, role, data_root, enforce_eligibility))
        common = {
            "session_date": pd.to_datetime(
                ["2006-12-28", "2006-12-29", "2007-01-03", "2007-01-05", "2007-01-08"]
            )
        }
        if role == "calendar":
            return pd.DataFrame({**common, "calendar_key": ["XNYS"] * 5})
        return pd.DataFrame(
            {
                **common,
                "security_sid": [str(pool.eligibility[0].security_sid)] * 5,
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
            enforce_eligibility=False,
        )
        return AssetPoolValuationViews(selection=frame, execution=frame)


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
    assert first.asset_pool_revision_id == boundary.pool.asset_pool_revision_id
    assert first.quality_gate_id == boundary.pool.quality_gate_id
    assert first.calendar_revision_id == boundary.pool.binding("calendar").dataset_revision_id
    assert tuple(item.security_sid for item in first.security_eligibility) == (
        boundary.pool.eligibility[0].security_sid,
    )
    assert (
        first.security_eligibility[0].effective_from
        == boundary.pool.eligibility[0].effective_from
    )
    assert {item.dataset_role for item in first.dataset_bindings} == {
        "benchmark_market",
        "calendar",
        "valuation_market",
    }
    assert first.factor_dataset_ids == tuple(sorted(_request().factor_dataset_ids, key=str))
    serialized = json.dumps(first.identity_document(), default=str, sort_keys=True)
    assert "frequency" not in serialized
    assert "schedule" not in serialized
    assert "evaluation_cohort" not in serialized
    assert "frequency" not in RunContextRequest.__dataclass_fields__
    assert boundary.load_calls == []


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
    assert all(
        item[3] for item in boundary.load_calls if item[1] != "valuation_market"
    )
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
    assert len(boundary.load_calls) == calls_after_cold * 2


def test_repin_rejects_any_asset_pool_identity_or_gate_drift(tmp_path: Path) -> None:
    original = _pool()
    drifted = replace(original, quality_gate_id=uuid.uuid4())
    boundary = FakeAssetPoolBoundary(original, repinned_pool=drifted)
    service = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    context = service.resolve(_request())

    with pytest.raises(RunContextError, match="quality_gate_id"):
        service.load_required_inputs(context)

    assert boundary.load_calls == []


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
        eligibility=(
            AssetPoolEligibility(
                security_sid=security_sid,
                listing_sid=listing_sid,
                security_key="fixture",
                name="Fixture Security",
                asset_class="equity",
                instrument_type="common_stock",
                venue_mic="XNYS",
                currency="USD",
                calendar_key="XNYS",
                effective_from=start,
                effective_to=None,
                observed_at=None,
                eligible=True,
                reason_codes=(),
            ),
        ),
    )
