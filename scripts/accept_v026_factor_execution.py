"""Read-only real-data acceptance for v0.26 mixed models and shared strategy execution."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from accept_v026_factor_data import LocalPublisher
from sqlalchemy import create_engine

from style_rotation.catalog.factor_selection import FactorExperimentSelection
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.config.contract_release import load_contract_release
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.experiment.framework_inputs import FrameworkInputResolver
from style_rotation.experiment.framework_runtime import (
    prepare_framework_execution,
    run_framework_experiment,
)
from style_rotation.experiment.run_context import ResolvedRunWindow, RunContextService
from style_rotation.factor.data_access import CatalogFactorDataService
from style_rotation.factor.library_contracts import FactorRegistry
from style_rotation.factor.materialization import FactorMaterializationService
from style_rotation.signal.materialization import SignalMaterializationService

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/v0.26/s3-execution-smoke"


def main():
    runtime = json.loads((ROOT / "deployment/active-runtime.json").read_text(encoding="utf-8"))
    load_contract_release(ROOT / "v0.26/contracts/contract_release.v0.26.0.json")
    registry = FactorRegistry.model_validate_json(
        (ROOT / "v0.26/contracts/registries/factors.v0.26.0.json").read_text(encoding="utf-8")
    )
    engine = create_engine(
        runtime["database_url"],
        connect_args={
            "options": "-c default_transaction_read_only=on",
        },
    )
    pools = AssetPoolService(engine)
    data_root = Path(runtime["output_root"]) / "asset-data"
    contexts = RunContextService.from_asset_pool_service(
        pools, project_root=ROOT, data_root=data_root
    )
    factors = FactorMaterializationService(LocalPublisher(), factor_root=OUT / "factors")
    service = CatalogFactorDataService(
        pools, contexts, factors, data_root=data_root, catalog=registry.catalog
    )
    pool = pools.resolve(profile="research_backtest", activation_channel="research_us_etf_exact20")
    chosen = sorted(
        {
            s.security_key
            for s in pool.asset_states
            if s.population_available
            and s.security_key.lower().split(":")[-1] in {"spy", "qqq", "iwm"}
        }
    )
    if len(chosen) != 3:
        raise ValueError("smoke_requires_spy_qqq_iwm")
    calendar = pools.load_dataset(
        pool, role="calendar", data_root=data_root, start=date(2024, 1, 1), end=date(2026, 6, 30)
    )
    days = sorted(pd.to_datetime(calendar.session_date).dt.date.unique())
    first = next(i for i, d in enumerate(days) if d >= date(2026, 5, 4))
    window = ResolvedRunWindow(
        requested_start=days[first],
        requested_end=days[-1],
        input_history_start=days[0],
        first_factor_ready_session=days[63],
        first_model_prediction_session=days[first],
        first_decision_session=days[first],
        first_execution_session=days[first + 1],
        last_valid_decision_session=days[-2],
        last_valid_execution_session=days[-1],
        result_end_session=days[-1],
    )
    timing = {
        "framework": "timing",
        "frequencies": ["weekly"],
        "triggered_target_exposure_percent": "30",
        "neutral_target_exposure_percent": 100,
        "rule": {
            "method": "expanding_percentile_hysteresis",
            "minimum_reference_observations": 126,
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
        "signals": {
            "factors": [
                {
                    "signal_key": "breadth",
                    "factor_id": "context.RSP_SPY_REL_LOGRET_63",
                    "transforms": [],
                }
            ],
            "model": {
                "family_key": "single_signal_identity",
                "ordered_signal_keys": ["breadth"],
                "parameter_preset_key": None,
                "training_preset_key": None,
                "target_key": None,
            },
            "output": "market_scalar",
        },
    }
    document = {
        "schema_version": "v0.26.framework_experiment.v1",
        "investment": {
            "activation_channel": pool.activation_channel,
            "selection": {"mode": "subset", "subject_keys": chosen},
        },
        "branches": [timing],
        "execution": {
            "composition": "latest_base_target_times_exposure",
            "independent_timing_base": "equal_weight_eligible_investments_at_decision",
            "simultaneous_update": "apply_both_then_net_once",
            "execution": "next_legal_investment_session_open",
            "cash": "zero_return_no_leverage",
        },
    }
    args = dict(
        window=window,
        resolver=FrameworkInputResolver(pools, contexts),
        contexts=contexts,
        factors=factors,
        signals=SignalMaterializationService(cache_root=OUT / "signals"),
        owned_data=service,
        maximum_signal_age=timedelta(days=5),
    )
    cases = []
    families = [
        "ridge_cross_sectional_regression",
        next(
            p.model_key
            for p in current_research_method_registry().training_presets
            if "lightgbm" in p.model_key
        ),
    ]
    for family in families:
        preset = next(
            p for p in current_research_method_registry().training_presets if p.model_key == family
        )
        cross = {
            "framework": "cross_sectional",
            "frequencies": ["weekly"],
            "top_k": 2,
            "holding_buffer_rank": 3,
            "allocation": "equal_weight_selected",
            "signals": {
                "factors": [
                    {
                        "signal_key": "momentum",
                        "factor_id": "core.total_return.w20",
                        "transforms": [{"transform": "cs_zscore"}],
                    },
                    {
                        "signal_key": "breadth",
                        "factor_id": "context.RSP_SPY_REL_LOGRET_63",
                        "transforms": [],
                    },
                ],
                "model": {
                    "family_key": family,
                    "ordered_signal_keys": ["momentum", "breadth"],
                    "parameter_preset_key": None,
                    "training_preset_key": preset.preset_key,
                    "target_key": "forward_rank_h5",
                },
                "output": "investment_security",
            },
        }
        document["branches"] = [cross, timing]
        selection = FactorExperimentSelection.model_validate(document)
        print("Preparing", family, flush=True)
        prepared = prepare_framework_execution(selection, **args)
        model = prepared.trained_models["cross_sectional"]
        market = pd.DataFrame(
            {
                "day": model.training_context.row_sessions,
                "value": model.training_context.features[:, 1],
            }
        )
        assert market.groupby("day").value.nunique().max() == 1
        assert np.nanstd(market.value) > 0 and model.stats.predicted_row_count > 0
        result = run_framework_experiment(selection, prepared_execution=prepared, **args)
        assert not result.branch_failures, result.branch_failures
        assert len(result.backtests) == 2 and result.promotion_allowed
        cases.append(
            {
                "case": family + "+timing",
                "folds": model.stats.fold_count,
                "predicted_rows": model.stats.predicted_row_count,
                "market_temporal_std": float(np.nanstd(market.value)),
                "backtests": len(result.backtests),
                "fingerprint": result.input_fingerprint,
            }
        )
        print(cases[-1], flush=True)
    document["branches"] = [timing]
    result = run_framework_experiment(FactorExperimentSelection.model_validate(document), **args)
    assert not result.branch_failures and len(result.backtests) == 2
    cases.append(
        {
            "case": "independent_market_timing",
            "backtests": len(result.backtests),
            "fingerprint": result.input_fingerprint,
        }
    )
    report = {
        "status": "passed",
        "database_access": "read_only_transactions",
        "publication": "local_validation_artifacts_only",
        "compute_release": "0.25.0",
        "catalog_release": registry.contract_version,
        "investment_assets": chosen,
        "requested_start": str(window.requested_start),
        "requested_end": str(window.requested_end),
        "history_start": str(window.input_history_start),
        "cases": cases,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    engine.dispose()
    print("passed", flush=True)


if __name__ == "__main__":
    main()
