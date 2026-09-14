"""Real-data P1 acceptance in the explicitly isolated PostgreSQL snapshot."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "data/v025-p1"
MANIFEST = ROOT / "v0.25/contract_release.v0.25.0.json"
DATABASE = (
    "postgresql+psycopg://style_rotation:style_rotation@127.0.0.1:55525/style_rotation_v025_p1"
)
SOURCE = OUTPUT / "asset-data"


def main() -> None:
    # This entry point never uses .env or a default database connection.
    os.environ["STYLE_ROTATION_CANDIDATE_MANIFEST"] = str(MANIFEST)
    os.environ["STYLE_ROTATION_DATABASE_URL"] = DATABASE
    os.environ["STYLE_ROTATION_DATA_ROOT"] = str(SOURCE)
    os.environ["STYLE_ROTATION_FACTOR_CACHE_DIRECTORY"] = str(OUTPUT / "factor-cache")
    os.environ["STYLE_ROTATION_SIGNAL_CACHE_DIRECTORY"] = str(OUTPUT / "signal-cache")
    from style_rotation.api.app import _production_runtime
    from style_rotation.catalog.products import current_product_registry
    from style_rotation.experiment.compilation import (
        DraftAssetSelection,
        DraftModelSelection,
        DraftSignalSelection,
        DraftStrategySelection,
        ExperimentDraftSelection,
    )
    from style_rotation.experiment.runtime import ExperimentRuntime, ExperimentTimingBinding
    from style_rotation.factor.materialization import FactorMaterializationRequest
    from style_rotation.persistence.session import create_postgres_engine
    from style_rotation.product.timing_inputs import (
        configuration_from_candidate,
        product_timing_stream_from_factors,
    )
    from style_rotation.signal.views import CrossSectionalRankStep

    engine = create_postgres_engine(DATABASE)
    production = _production_runtime(engine, project_root=ROOT)
    candidate = next(
        c
        for c in current_product_registry().deployment_candidates
        if c.product_key == "CN_ETF_INDUSTRY_M_EW5_K2_NATR20_F0"
    )
    pool = production.asset_pools.resolve(
        profile="research_backtest", activation_channel="research_cn_etf_industry6"
    )
    sids = tuple(
        sorted(
            {
                s.security_sid
                for s in pool.asset_states
                if s.security_key in candidate.parent.security_allowlist
            },
            key=str,
        )
    )
    parent = candidate.parent
    draft = ExperimentDraftSelection(
        activation_channel="research_cn_etf_industry6",
        asset_selection=DraftAssetSelection(
            candidate.parent.asset_selection_mode,
            sids if candidate.parent.asset_selection_mode == "subset" else (),
        ),
        signals=tuple(
            DraftSignalSelection(f"f{i}", f, (CrossSectionalRankStep(),))
            for i, f in enumerate(parent.factor_definition_ids)
        ),
        models=(
            DraftModelSelection("ew5", parent.model_family_key, tuple(f"f{i}" for i in range(5))),
        ),
        strategies=(
            DraftStrategySelection(
                "p1", "ew5", "cross_section_rank_top_k_etf", "k2", ("monthly",), "formal"
            ),
        ),
    )
    print("Compiling frozen P1", flush=True)
    choices = production.compiler.window_choices(draft)
    print(
        [
            (c.policy_choice_key, str(c.window.requested_start), str(c.window.result_end_session))
            for c in choices
        ],
        flush=True,
    )
    selected = max(
        choices, key=lambda c: (c.window.result_end_session, -c.window.requested_start.toordinal())
    )
    plan, choice = production.compiler.build_plan(draft, window_choice_id=selected.choice_id)
    print(f"Resolved window: {choice.window}", flush=True)
    runtime = ExperimentRuntime(
        run_contexts=production.run_contexts, factors=production.factors, signals=production.signals
    )

    def progress(event):
        if event.completed_units == event.total_units:
            print(f"{event.stage_key}: {event.status}", flush=True)

    baseline = runtime.run(plan, on_progress=progress)
    if baseline.branch_failures:
        raise RuntimeError(str(baseline.branch_failures))
    print("Real parent completed", flush=True)
    anchor_pool = production.asset_pools.resolve(
        profile="research_backtest", activation_channel="research_cn_etf_style9_plus_star1"
    )
    anchor_sid = next(
        s.security_sid
        for s in anchor_pool.asset_states
        if s.security_key == candidate.timing.anchor_security
    )
    calendar = production.asset_pools.load_dataset(anchor_pool, role="calendar", data_root=SOURCE)
    calendar = calendar.loc[calendar.calendar_key.eq("XSHG")].copy()
    calendar["session_date"] = pd.to_datetime(calendar.session_date).dt.date
    calendar = calendar.sort_values("session_date")
    start = min(
        s.effective_from
        for s in anchor_pool.asset_states
        if s.security_sid == anchor_sid and s.population_available and s.effective_from is not None
    )
    window = replace(plan.run_context_request.window, input_history_start=start)
    anchor_request = replace(
        plan.run_context_request,
        activation_channel=anchor_pool.activation_channel,
        asset_pool_revision_id=anchor_pool.asset_pool_revision_id,
        selected_security_sids=(anchor_sid,),
        window=window,
    )
    anchor_inputs = production.run_contexts.load_required_inputs(
        production.run_contexts.resolve(anchor_request)
    )
    configuration = configuration_from_candidate(
        MANIFEST,
        candidate_key=candidate.product_key,
        product_version_id=uuid4(),
        anchor_security_sid=anchor_sid,
        history_start_session=start,
    )
    print(
        "Anchor",
        start,
        anchor_inputs.context.calendar_keys,
        anchor_inputs.context.security_asset_states[:3],
        flush=True,
    )
    timing_factors = production.factors.materialize(
        anchor_inputs, FactorMaterializationRequest((configuration.factor_definition_id,), start)
    )
    cutoffs = {
        r.session_date: pd.Timestamp(r.close_at_utc).to_pydatetime()
        for r in calendar.itertuples(index=False)
        if start <= r.session_date <= window.result_end_session
    }
    import numpy as np

    from style_rotation.factor.materialization import load_factor_dataset

    frozen_path = Path(
        "C:/Users/17866/QuantWork/CrosssectionalTimingResearch-runtime/cn/timing/v0_4/x1_market_asset_atomic/01_factor_values/market_factor_values_long.parquet"
    )
    frozen = pd.read_parquet(frozen_path)
    frozen = frozen.loc[
        (frozen.pool == "INDUSTRY") & (frozen.factor_id == "cn_etf_timing.natr.w20")
    ].copy()
    frozen["session_date"] = pd.to_datetime(frozen.session_date).dt.date
    actual = load_factor_dataset(timing_factors, "factor_value_daily").copy()
    actual["session_date"] = pd.to_datetime(actual.session_date).dt.date
    compared = actual.merge(
        frozen[["session_date", "raw_value"]], on="session_date", validate="one_to_one"
    )
    finite = compared.value.notna() & compared.raw_value.notna()
    missing_mismatch = int((compared.value.isna() != compared.raw_value.isna()).sum())
    error = float(
        np.max(
            np.abs(
                compared.loc[finite, "value"].astype(float)
                - compared.loc[finite, "raw_value"].astype(float)
            )
        )
    )
    parity = {
        "observations": len(compared),
        "finite_pairs": int(finite.sum()),
        "missing_mismatch": missing_mismatch,
        "max_absolute_error": error,
        "tolerance": 1e-12,
    }
    print("OHLCV to frozen NATR parity", parity, flush=True)
    print(
        compared.loc[
            finite
            & ((compared.value.astype(float) - compared.raw_value.astype(float)).abs() > 1e-12),
            ["session_date", "value", "raw_value"],
        ]
        .head(10)
        .to_string(),
        flush=True,
    )
    assert missing_mismatch == 0 and error <= 1e-12, "real_factor_does_not_match_frozen_research"
    stream = product_timing_stream_from_factors(
        configuration, timing_factors, decision_cutoffs=cutoffs
    )
    timed_plan = replace(
        plan,
        task_id=uuid4(),
        timing_bindings=tuple(
            ExperimentTimingBinding(b.cell_request_id, configuration.method, stream)
            for b in plan.branches
        ),
    )
    timed_plan = replace(timed_plan, task_id=uuid5(NAMESPACE_URL, timed_plan.fingerprint))
    timed = runtime.run(timed_plan, on_progress=progress)
    if timed.branch_failures:
        raise RuntimeError(str(timed.branch_failures))
    from sqlalchemy import text

    from style_rotation.experiment.runtime import ExperimentTaskSnapshot
    from style_rotation.product.management import ProductManagementService
    from style_rotation.product.persistence import ProductDefinitionSeed
    from style_rotation.product.promotion import ProductPromotionRequest, ProductPromotionService
    from style_rotation.product.rotation_promotion import RotationPromotionRequest

    product_root = OUTPUT / "product-evidence"
    promotions = ProductPromotionService(engine, product_root=product_root)

    def promote(result, key, role, parent_id=None):
        now = datetime.now(UTC)
        snapshot = ExperimentTaskSnapshot(
            result.task_id, result.plan_fingerprint, "completed", now, now, (), result=result
        )
        definition = ProductDefinitionSeed(
            product_key=key,
            display_name="行业月频 EW5 Top2"
            + (" · NATR20 择时 F0" if role == "overlay" else " · 父策略"),
            description=(
                "v0.25 独立候选实例。行业六只 ETF、月末等权五因子 Top2；"
                "择时输入独立绑定 510300。真实回测验收区间为 2022-01-04 至 2026-08-27，"
                "早期完整研究区间的经济复现仍待验收。"
            ),
        )
        with engine.connect() as connection:
            exists = connection.execute(
                text("SELECT 1 FROM product.product_definition WHERE product_key=:key"),
                {"key": key},
            ).scalar()
        if exists:
            ProductManagementService(engine, product_root=product_root).update_metadata(
                key, definition
            )
        return promotions.promote_rotation(
            snapshot,
            ProductPromotionRequest(
                definition=definition,
                source_experiment_run_id=result.cells[0].experiment_run_id,
                user_confirmation=True,
            ),
            rotation=RotationPromotionRequest(
                manifest_path=MANIFEST,
                candidate_key=candidate.product_key,
                role=role,
                parent_product_version_id=parent_id,
                anchor_security_sid=anchor_sid if role == "overlay" else None,
                timing_input_activation_channel="production_cn_etf_style9_plus_star1"
                if role == "overlay"
                else None,
            ),
            inputs=result.inputs,
            timing_factors=timing_factors if role == "overlay" else None,
        )

    parent_product = promote(baseline, "cn_etf_industry_m_ew5_k2_parent", "parent")
    print("Parent promoted", parent_product.product_version_id, flush=True)
    timing_product = promote(
        timed, candidate.product_key.lower(), "overlay", parent_product.product_version_id
    )
    print("Timing promoted", timing_product.product_version_id, flush=True)
    management = ProductManagementService(engine, product_root=product_root)
    for product in (parent_product, timing_product):
        with engine.connect() as connection:
            generation = connection.execute(
                text(
                    "SELECT d.generation FROM product.deployment d "
                    "JOIN product.product_definition p USING(product_definition_id) "
                    "WHERE p.product_key=:key"
                ),
                {"key": product.product_key},
            ).scalar_one_or_none()
        management.activate(
            product.product_key,
            product_version_id=product.product_version_id,
            expected_generation=generation or 0,
        )
    print("Candidate-only deployments active", flush=True)
    from style_rotation.data.refresh.production_current import ProductionCurrentRefreshCommand
    from style_rotation.product.rotation_scheduler import assemble_rotation_timing_service
    from style_rotation.product.runtime import ProductRecommendationService
    from style_rotation.product.timing_plan import TimingAnchorPlanFactory

    refresh = ProductionCurrentRefreshCommand(
        ROOT, DATABASE, SOURCE / "production-current", history_start_session=start
    )
    parents = ProductRecommendationService(
        engine,
        compiler=production.compiler,
        run_contexts=production.run_contexts,
        factors=production.factors,
        signals=production.signals,
        product_root=product_root,
        production_refresh=refresh,
    )
    timing_service = assemble_rotation_timing_service(
        engine,
        product_version_ids=(timing_product.product_version_id,),
        product_root=product_root,
        refresh=refresh,
        run_contexts=production.run_contexts,
        factors=production.factors,
        plan_factory=TimingAnchorPlanFactory(production.asset_pools, SOURCE),
        parents=parents,
    )
    live = timing_service.run_due(timing_product.product_key)
    print(
        "Real daily recommendation", live.refreshed_session, live.current.asset_weights, flush=True
    )
    from fastapi.testclient import TestClient

    from style_rotation.api.app import _CurrentDatabaseReader, create_app

    restarted = assemble_rotation_timing_service(
        engine,
        product_version_ids=(timing_product.product_version_id,),
        product_root=product_root,
        refresh=refresh,
        run_contexts=production.run_contexts,
        factors=production.factors,
        plan_factory=TimingAnchorPlanFactory(production.asset_pools, SOURCE),
        parents=parents,
    )
    assert restarted.current(timing_product.product_key).fingerprint == live.current.fingerprint
    app = create_app(
        reader=_CurrentDatabaseReader(engine, DATABASE),
        asset_pools=production.asset_pools,
        product_management=management,
        product_recommendations=parents,
        product_timing=restarted,
    )
    with TestClient(app) as client:
        prefix = f"/api/v2/current/products/{timing_product.product_key}/timing"
        response = client.get(prefix)
        response.raise_for_status()
        view = response.json()
        rerun = client.post(
            prefix + "/run",
            params={"expected_product_version_id": str(timing_product.product_version_id)},
        )
        rerun.raise_for_status()
        assert rerun.json()["reused"] and rerun.json()["target_identity"] == view["target_identity"]
        capability = client.get("/api/v2/current/product-timing")
        capability.raise_for_status()
        assert capability.json()[0]["product_version_id"] == str(timing_product.product_version_id)
        assert client.get("/api/v2/runtime-status").json()["context"]["system_version"] == "0.25.0"
    print("Restart, API read, version-bound repeat run verified", flush=True)
    report = {
        "status": "real_recommendation_completed",
        "candidate": candidate.product_key,
        "release": timed.context.contract_release_sha256,
        "product_version_id": str(timing_product.product_version_id),
        "recommendation_date": str(live.refreshed_session),
        "factor_parity": parity,
        "api_view": view,
        "restart_and_api_repeat_passed": True,
        "parent_version_id": str(parent_product.product_version_id),
        "window": str(choice.window),
        "timing_observations": len(stream.events),
        "parent_cost_branches": len(baseline.cells),
        "timing_cost_branches": len(timed.cells),
        "completed_at": datetime.now(UTC).isoformat(),
    }
    target = ROOT / "reports/v0.25/p1-real-chain.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
