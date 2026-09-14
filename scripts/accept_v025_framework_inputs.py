"""Verify WP2 against candidate ETF data without publishing product recommendations."""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    os.environ["STYLE_ROTATION_CANDIDATE_MANIFEST"] = str(
        ROOT / "v0.25/contract_release.v0.25.0.json"
    )
    from sqlalchemy import create_engine, text

    from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
    from style_rotation.data.asset_pool import AssetPoolService
    from style_rotation.experiment.framework_inputs import FrameworkInputResolver
    from style_rotation.experiment.run_context import ResolvedRunWindow, RunContextService
    from style_rotation.factor.materialization import FactorMaterializationService
    from style_rotation.signal.materialization import SignalMaterializationService, load_signal_rows

    engine = create_engine(
        "postgresql+psycopg://style_rotation:style_rotation@127.0.0.1:55525/style_rotation_v025_p1"
    )
    with engine.connect() as connection:
        assert connection.scalar(text("select current_database()")) == "style_rotation_v025_p1"
    pools = AssetPoolService(engine)
    contexts = RunContextService.from_asset_pool_service(
        pools, project_root=ROOT, data_root=ROOT / "data/v025-p1/asset-data"
    )
    selection = FrameworkExperimentSelection.model_validate(
        {
            "schema_version": "v0.25.framework_experiment.v1",
            "investment": {
                "activation_channel": "research_cn_etf_industry6",
                "selection": {"mode": "all_pool", "subject_keys": []},
            },
            "branches": [
                {
                    "framework": "timing",
                    "frequencies": ["daily", "weekly", "monthly"],
                    "signals": {
                        "sources": [
                            {
                                "source_key": "index_data",
                                "source_kind": "ohlcv",
                                "activation_channel": "research_cn_etf_style9_plus_star1",
                                "dataset_role": "valuation_market",
                                "selection": {"mode": "subset", "subject_keys": ["cn:xshg:510300"]},
                            }
                        ],
                        "factors": [
                            {
                                "signal_key": "index_return",
                                "source_key": "index_data",
                                "definition_id": "core.total_return.w5",
                                "transforms": [],
                            }
                        ],
                        "model": {
                            "family_key": "single_signal_identity",
                            "ordered_signal_keys": ["index_return"],
                            "parameter_preset_key": None,
                            "training_preset_key": None,
                            "target_key": None,
                        },
                        "output": {"method": "single_subject", "axis": "portfolio_scalar"},
                    },
                    "rule": {
                        "method": "expanding_percentile_hysteresis",
                        "minimum_reference_observations": 252,
                        "entry_percentile": "0.8",
                        "exit_percentile": "0.6",
                        "risk_map": 1,
                        "first_ready_policy": "neutral",
                        "reference_frequency": "daily",
                        "reference_policy": "finite_observations_strictly_before_current",
                        "percentile_tie_policy": "historical_less_than_or_equal",
                        "pre_ready_state": "neutral",
                        "post_ready_missing_state": "carry_last_valid",
                    },
                    "triggered_target_exposure_percent": "30",
                    "neutral_target_exposure_percent": 100,
                }
            ],
            "execution": {
                "composition": "latest_base_target_times_exposure",
                "independent_timing_base": "equal_weight_eligible_investments_at_decision",
                "simultaneous_update": "apply_both_then_net_once",
                "execution": "next_legal_investment_session_open",
                "cash": "zero_return_no_leverage",
            },
        }
    )
    window = ResolvedRunWindow(
        requested_start=date(2026, 8, 3),
        requested_end=date(2026, 8, 27),
        input_history_start=date(2026, 7, 1),
        first_factor_ready_session=date(2026, 8, 3),
        first_model_prediction_session=date(2026, 8, 3),
        first_decision_session=date(2026, 8, 3),
        first_execution_session=date(2026, 8, 4),
        last_valid_decision_session=date(2026, 8, 26),
        last_valid_execution_session=date(2026, 8, 27),
        result_end_session=date(2026, 8, 27),
    )
    resolver = FrameworkInputResolver(pools, contexts)
    resolved = resolver.resolve(selection, window=window)
    factors = FactorMaterializationService.from_engine(
        engine, factor_root=ROOT / "data/v025-p1/deployment-factor-cache"
    )
    signals = SignalMaterializationService(cache_root=ROOT / "data/v025-p1/deployment-signal-cache")
    if "--framework" in sys.argv:
        accept_framework(selection, resolver, contexts, factors, signals)
        return
    first = resolver.materialize(resolved, factors=factors, signals=signals)[0]
    second = resolver.materialize(resolved, factors=factors, signals=signals)[0]
    assert first.signals.dataset_id == second.signals.dataset_id
    assert second.signals.reused
    source = resolved.branches[0].sources[0]
    rows = load_signal_rows(first.signals, axis="security_panel")
    market = contexts.load_required_inputs(source.context).frame("valuation_market")
    sid = str(source.context.available_security_sids[0])
    market = market.loc[market.security_sid.astype(str) == sid].sort_values("session_date")
    expected = market.set_index("session_date").close_adj.pct_change(5, fill_method=None)
    actual = rows.set_index("session_date").value
    paired = actual.to_frame("actual").join(expected.rename("expected")).dropna()
    error = float((paired.actual - paired.expected).abs().max())
    assert len(paired) > 10 and error < 1e-12
    assert len(resolved.investment.available_security_sids) == 6
    assert len(source.context.available_security_sids) == 1
    report = {
        "status": "passed_real_ohlcv_input_pipeline_not_strategy_backtest",
        "investment_pool": resolved.investment.activation_channel,
        "investment_count": 6,
        "source_pool": source.context.activation_channel,
        "source_security": "cn:xshg:510300",
        "source_count": 1,
        "source_run_context_id": source.context.run_context_id,
        "investment_run_context_id": resolved.investment.run_context_id,
        "factor_dataset_revisions": [str(x) for x in first.factors.dataset_revision_ids],
        "signal_dataset_id": str(first.signals.dataset_id),
        "repeat_reused": second.signals.reused,
        "verified_return_observations": len(paired),
        "maximum_absolute_error": error,
        "product_or_recommendation_modified": False,
        "timing_state_evaluated": False,
    }
    (ROOT / "reports/v0.25/wp2-real-inputs.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False))


def accept_framework(selection, resolver, contexts, factors, signals):
    from copy import deepcopy
    from datetime import timedelta

    from style_rotation.catalog.strategy_framework import FrameworkExperimentSelection
    from style_rotation.experiment.framework_runtime import run_framework_experiment
    from style_rotation.experiment.run_context import ResolvedRunWindow

    document = selection.model_dump(mode="json")
    cross_signals = deepcopy(document["branches"][0]["signals"])
    cross_signals["sources"][0].update(
        activation_channel="research_cn_etf_industry6",
        selection={"mode": "all_pool", "subject_keys": []},
    )
    cross_signals["output"] = {"method": "same_security_identity", "axis": "investment_security"}
    document["branches"].append(
        {
            "framework": "cross_sectional",
            "signals": cross_signals,
            "frequencies": ["daily", "weekly", "monthly"],
            "top_k": 2,
            "allocation": "equal_weight_selected",
        }
    )
    window = ResolvedRunWindow(
        requested_start=date(2026, 1, 5),
        requested_end=date(2026, 8, 27),
        input_history_start=date(2024, 1, 2),
        first_factor_ready_session=date(2024, 2, 1),
        first_model_prediction_session=date(2024, 2, 1),
        first_decision_session=date(2026, 1, 5),
        first_execution_session=date(2026, 1, 6),
        last_valid_decision_session=date(2026, 8, 26),
        last_valid_execution_session=date(2026, 8, 27),
        result_end_session=date(2026, 8, 27),
    )
    report = []
    for mode in ("cross_sectional", "timing", "combined"):
        config = deepcopy(document)
        if mode != "combined":
            config["branches"] = [b for b in config["branches"] if b["framework"] == mode]
        result = run_framework_experiment(
            FrameworkExperimentSelection.model_validate(config),
            window=window,
            resolver=resolver,
            contexts=contexts,
            factors=factors,
            signals=signals,
            maximum_signal_age=timedelta(days=10),
        )
        assert len(result.backtests) == (18 if mode == "combined" else 6)
        for target in result.targets:
            paths = [
                p for p in result.backtests if p.target_plan.fingerprint == target.plan.fingerprint
            ]
            assert len(paths) == 2
            for path in paths:
                assert (path.daily_path.net_nav > 0).all()
                assert (path.daily_path.reserve_weight >= -1e-12).all()
                rate = (
                    0.001 if path.request.cost_profile_key == "standard_10bps_per_side" else 0.002
                )
                fee_error = float(
                    (
                        path.daily_path.transaction_cost_fraction
                        - path.daily_path.gross_traded_fraction * rate
                    )
                    .abs()
                    .max()
                )
                assert fee_error < 1e-12
                report.append(
                    {
                        "mode": mode,
                        "cross_frequency": target.cross_sectional_frequency,
                        "timing_frequency": target.timing_frequency,
                        "cost": path.request.cost_profile_key,
                        "target_fingerprint": target.plan.fingerprint,
                        "decisions": len(target.plan.decisions),
                        "sessions": len(path.daily_path),
                        "net_nav": float(path.daily_path.net_nav.iloc[-1]),
                        "trades": len(path.trades),
                        "maximum_fee_reconciliation_error": fee_error,
                    }
                )
        print(mode, len(result.backtests), "paths passed")
    (ROOT / "reports/v0.25/wp3-real-framework.json").write_text(
        json.dumps(
            {
                "status": "passed_programmatic_three_modes",
                "paths": report,
                "product_migration": False,
                "frontend_connected": False,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
