"""Real consumer reads; no database mutation or manual data backfill."""

import json
import os
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import pandas as pd
import pytest
from sqlalchemy import create_engine

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.experiment.run_context import (
    ResolvedRunWindow,
    RunContextRequest,
    RunContextService,
)
from style_rotation.experiment.unified_eligibility import resolve_investment_eligibility

pytestmark = pytest.mark.integration


def test_candidate_run_context_reads_eqr_from_pinned_unified_history(monkeypatch):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        root = Path(cfg["output_root"]) / "asset-data"
        pools = AssetPoolService(engine)
        assets = UnifiedAssetData(engine, root)
        service = RunContextService(
            pools, project_root=Path.cwd(), data_root=root, unified_assets=assets
        )
        pool = pools.resolve(
            profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
        )
        sid = UUID("e9d6af5d-8c33-5697-9d9c-57ed828c87ac")
        request = RunContextRequest(
            profile=pool.profile,
            activation_channel=pool.activation_channel,
            asset_pool_revision_id=pool.asset_pool_revision_id,
            asset_selection_mode="subset",
            selected_security_sids=(sid,),
            factor_dataset_ids=(),
            window=ResolvedRunWindow(
                requested_start=date(2026, 6, 1),
                requested_end=date(2026, 9, 29),
                input_history_start=date(2021, 9, 3),
                first_factor_ready_session=date(2026, 6, 1),
                first_model_prediction_session=date(2026, 6, 1),
                first_decision_session=date(2026, 6, 2),
                first_execution_session=date(2026, 6, 3),
                last_valid_decision_session=date(2026, 9, 28),
                last_valid_execution_session=date(2026, 9, 29),
                result_end_session=date(2026, 9, 29),
            ),
        )
        calendar = pools.load_dataset(
            pool, role="calendar", data_root=root, enforce_asset_state=False
        )
        days = pd.to_datetime(calendar.session_date).dt.date
        sessions = tuple(
            sorted(
                set(
                    d
                    for d in days
                    if request.window.input_history_start <= d <= request.window.result_end_session
                )
            )
        )
        selected = InvestmentScope("manual_members", security_sids=(sid,)).timeline(
            assets, start=sessions[0], end=sessions[-1]
        )
        investment = resolve_investment_eligibility(
            assets,
            selected,
            known_at=datetime.now(UTC),
            sessions=sessions,
            factor_history_sessions=2,
            model_readiness_sessions=0,
        )
        from style_rotation.data.asset_selection import resolve_asset_selection

        catalog = resolve_asset_selection(
            assets,
            InvestmentScope("manual_members", security_sids=(sid,)),
            start=sessions[0],
            end=sessions[-1],
        )
        from style_rotation.experiment.market_environment import (
            resolve_market_execution_environment,
        )
        from style_rotation.experiment.window import resolve_unified_window

        environment = resolve_market_execution_environment(
            pool.runtime_scope(visible_security_sids=frozenset((sid,)))
        )
        benchmark = pools.load_dataset(
            pool,
            role=environment.benchmark_dataset_role,
            data_root=root,
            start=sessions[0],
            end=sessions[-1],
            enforce_asset_state=False,
            reference_security_key=environment.benchmark_subject_security_key,
        )
        values = pd.to_numeric(benchmark.close_adj, errors="coerce")
        benchmark_days = set(
            pd.to_datetime(
                benchmark.loc[values.gt(0) & values.lt(float("inf")), "session_date"]
            ).dt.date
        )
        automatic_window, _ = resolve_unified_window((investment,), benchmark_days=benchmark_days)
        assert automatic_window.result_end_session == date(2026, 9, 29)
        assert automatic_window.first_decision_session <= date(2026, 6, 1)
        automatic_context = service.resolve_qualified_unified(
            replace(request, window=automatic_window),
            investment=investment,
            known_at=datetime.now(UTC),
            catalog_selection=catalog,
        )
        assert automatic_context.unified_investment == investment
        service.require_current_unified_inputs(automatic_context)
        qualified = service.resolve_qualified_unified(
            request, investment=investment, known_at=datetime.now(UTC), catalog_selection=catalog
        )
        from style_rotation.catalog.strategy_framework import InvestmentSelection
        from style_rotation.experiment.framework_inputs import (
            FrameworkInputResolver,
            FrameworkInputSnapshot,
        )

        selected_key = next(s.security_key for s in pool.asset_states if s.security_sid == sid)
        from style_rotation.catalog.strategy_framework import SubjectSelection
        from style_rotation.experiment.framework_inputs import FrameworkCatalogInput

        snapshot = FrameworkInputSnapshot(
            (pool,),
            (("investment", investment),),
            datetime.now(UTC),
            (
                (
                    "investment",
                    FrameworkCatalogInput(
                        pool.activation_channel,
                        SubjectSelection(mode="subset", subject_keys=(selected_key,)),
                        catalog,
                    ),
                ),
            ),
        )
        original_resolve = pools.resolve

        def fixed_pool(**kwargs):
            assert kwargs.get("asset_pool_revision_id") == pool.asset_pool_revision_id
            return original_resolve(**kwargs)

        with monkeypatch.context() as fixed:
            fixed.setattr(pools, "resolve", fixed_pool)
            bound = FrameworkInputResolver(pools, service).resolve_investment(
                InvestmentSelection.model_validate(
                    {
                        "activation_channel": pool.activation_channel,
                        "selection": {"mode": "subset", "subject_keys": [selected_key]},
                    }
                ),
                window=request.window,
                snapshot=snapshot,
            )
        assert bound.run_context_id == qualified.run_context_id
        assert qualified.identity_document()["schema"].endswith("v8")
        pinned = qualified
        assert len(pinned.unified_valuation) == 1
        assert pinned.unified_valuation[0].identities
        service.require_current_unified_inputs(qualified)
        from types import SimpleNamespace

        from style_rotation.experiment.execution_constraints import (
            build_execution_constraint_index,
            can_enter,
            has_frozen_evidence,
        )
        from style_rotation.model.runtime import _eligible_grid
        from style_rotation.strategy.framework_runtime import eligible_subjects_on_session

        index = build_execution_constraint_index(qualified)
        assert can_enter(index, str(sid), date(2026, 9, 29))
        assert not has_frozen_evidence(index, str(sid), date(2026, 9, 29))
        model_days, model_sids = _eligible_grid(qualified, (date(2026, 9, 29),))
        assert len(model_days) == 1 and model_sids.tolist() == [str(sid)]
        assert eligible_subjects_on_session(
            SimpleNamespace(context=qualified), date(2026, 9, 29)
        ) == {str(sid)}
        rebound = qualified.bind_factor_dataset_ids((UUID(int=999),))
        assert rebound.unified_investment == investment
        original_status_reader = assets.status_references
        with monkeypatch.context() as changed:
            changed.setattr(
                assets,
                "status_references",
                lambda *args, **kwargs: {
                    key: replace(value, source_fingerprint="f" * 64) if value is not None else None
                    for key, value in original_status_reader(*args, **kwargs).items()
                },
            )
            with pytest.raises(ValueError, match="investment_status_changed_recompile"):
                service.require_current_unified_inputs(qualified)
        with pytest.raises(ValueError, match="unified_valuation_security_scope_differs"):
            bad_item = replace(
                investment.asset_inputs[0],
                reference=replace(investment.asset_inputs[0].reference, price=None),
            )
            # Constructing the frozen context cannot silently discard absent prices.
            replace(qualified, unified_investment=replace(investment, asset_inputs=(bad_item,)))

        def no_head_lookup(*args, **kwargs):
            raise AssertionError("consumer must read frozen references")

        monkeypatch.setattr(assets, "security_reference", no_head_lookup)
        monkeypatch.setattr(assets, "status_reference", no_head_lookup)
        monkeypatch.setattr(assets, "membership_reference", no_head_lookup)
        recovered = service.load_required_inputs(qualified)
        assert recovered.frame("valuation_market").session_date.max().date() == date(2026, 9, 29)
        assert recovered.execution_market().session_date.max().date() == date(2026, 9, 29)
        inputs = service.load_required_inputs(pinned)
        execution = inputs.execution_market()
        assert execution.session_date.max().date() == date(2026, 9, 29)
        assert set(execution.security_sid.astype(str)) == {str(sid)}
        assert not execution.session_date.duplicated().any()
        assert "source_dataset_revision_id" in execution.columns
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "channel",
    [
        "research_us_etf_exact20",
        "research_cn_etf_style9_plus_star1",
        "research_cn_etf_industry6",
    ],
)
def test_candidate_etf_consumer_uses_unified_prices(channel, monkeypatch):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        root = Path(cfg["output_root"]) / "asset-data"
        pools = AssetPoolService(engine)
        assets = UnifiedAssetData(engine, root)
        service = RunContextService(
            pools, project_root=Path.cwd(), data_root=root, unified_assets=assets
        )
        pool = pools.resolve(profile="research_backtest", activation_channel=channel)
        sid = sorted(pool.available_security_sids, key=str)[0]
        request = RunContextRequest(
            profile=pool.profile,
            activation_channel=channel,
            asset_pool_revision_id=pool.asset_pool_revision_id,
            asset_selection_mode="subset",
            selected_security_sids=(sid,),
            factor_dataset_ids=(),
            window=ResolvedRunWindow(
                requested_start=date(2026, 9, 21),
                requested_end=date(2026, 9, 29),
                input_history_start=date(2026, 9, 1),
                first_factor_ready_session=date(2026, 9, 21),
                first_model_prediction_session=date(2026, 9, 21),
                first_decision_session=date(2026, 9, 22),
                first_execution_session=date(2026, 9, 23),
                last_valid_decision_session=date(2026, 9, 28),
                last_valid_execution_session=date(2026, 9, 29),
                result_end_session=date(2026, 9, 29),
            ),
        )
        from types import SimpleNamespace

        from style_rotation.experiment.framework_inputs import FrameworkInputResolver
        from style_rotation.experiment.framework_session import FrameworkDraft
        from style_rotation.experiment.framework_snapshot import (
            build_framework_snapshot,
            resolve_snapshot_window,
        )
        from tests.unit.test_v025_framework_inputs import draft as sample_draft

        key = next(s.security_key for s in pool.asset_states if s.security_sid == sid)
        document = sample_draft()
        document["investment"] = {
            "activation_channel": channel,
            "selection": {"mode": "subset", "subject_keys": [key]},
        }
        document["branches"][0]["signals"]["sources"][0].update(
            activation_channel=channel, selection={"mode": "subset", "subject_keys": [key]}
        )
        draft = FrameworkDraft(selection=document, start=date(2026, 9, 21))
        compiler = SimpleNamespace(pools=pools, contexts=service, data_root=root)
        # This is a pinned historical read test, not a live-today freshness assertion.
        monkeypatch.setattr(
            "style_rotation.data.manual_selection.current_selection_day",
            lambda *a, **kw: date(2026, 9, 29),
        )
        snapshot = build_framework_snapshot(compiler, draft)
        window, _, _ = resolve_snapshot_window(
            compiler, draft, snapshot, profile="research_backtest"
        )
        resolved = FrameworkInputResolver(pools, service).resolve(
            draft.selection, window=window, snapshot=snapshot
        )
        from style_rotation.factor.data_access import CatalogFactorDataService

        factor_plan = CatalogFactorDataService(pools, service, None, data_root=root).resolve(
            ("core.total_return.w5",),
            investment=draft.selection.investment,
            start=window.input_history_start,
            end=window.result_end_session,
            pinned_pools={channel: pool},
            unified_snapshot=snapshot,
        )
        native = factor_plan.groups[0].context
        assert native.unified_investment is not None
        assert native.unified_valuation == resolved.investment.unified_valuation
        assert (
            service.load_required_inputs(native).execution_market().session_date.max().date()
            == window.result_end_session
        )
        assert resolved.investment.unified_investment is not None
        assert all(
            s.context.unified_investment is not None for b in resolved.branches for s in b.sources
        )
        assert window.result_end_session == min(
            pool.binding("calendar").coverage_end,
            pool.binding("benchmark_market").coverage_end,
            max(
                i.valid_price_sessions[-1]
                for i in snapshot.investment("investment").asset_inputs
                if i.valid_price_sessions
            ),
        )
        assert (
            service.load_required_inputs(resolved.investment)
            .execution_market()
            .session_date.max()
            .date()
            == window.result_end_session
        )
        context = service.resolve_unified(request, known_at=datetime.now(UTC))
        inputs = service.load_required_inputs(context)
        assert inputs.frame("valuation_market").session_date.max().date() == date(2026, 9, 29)
        assert inputs.execution_market().session_date.max().date() == date(2026, 9, 29)
        assert set(inputs.execution_market().security_sid.astype(str)) == {str(sid)}
    finally:
        engine.dispose()
