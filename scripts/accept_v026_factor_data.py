"""Read production inputs with read-only transactions; write only local test artifacts."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import pandas as pd
from sqlalchemy import create_engine

from style_rotation.catalog.strategy_framework import InvestmentSelection, SubjectSelection
from style_rotation.config.contract_release import load_contract_release
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.experiment.run_context import RunContextService
from style_rotation.factor.data_access import CatalogFactorDataService, FactorDataError
from style_rotation.factor.library_contracts import FactorRegistry
from style_rotation.factor.materialization import FactorMaterializationService

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports/v0.26/s2-data-smoke"


class LocalPublisher:
    """Fixture publication identity only; no database registration or activation."""

    def publish_dataset_revision(self, manifest, *, knowledge_cutoff_at, inputs):
        return uuid5(NAMESPACE_URL, "v026-local-validation:" + manifest.revision_fingerprint)


def main():
    runtime = json.loads((ROOT / "deployment/active-runtime.json").read_text(encoding="utf-8"))
    candidate = ROOT / "v0.26/contracts"
    load_contract_release(candidate / "contract_release.v0.26.0.json")
    registry = FactorRegistry.model_validate_json(
        (candidate / "registries/factors.v0.26.0.json").read_text(encoding="utf-8")
    )
    engine = create_engine(
        runtime["database_url"], connect_args={"options": "-c default_transaction_read_only=on"}
    )
    pools = AssetPoolService(engine)
    contexts = RunContextService.from_asset_pool_service(
        pools, project_root=ROOT, data_root=(Path(runtime["output_root"]) / "asset-data")
    )
    factors = FactorMaterializationService(LocalPublisher(), factor_root=OUT / "factors")
    service = CatalogFactorDataService(
        pools,
        contexts,
        factors,
        data_root=(Path(runtime["output_root"]) / "asset-data"),
        catalog=registry.catalog,
    )
    stocks = pools.resolve(
        profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
    )
    chosen = tuple(
        sorted(
            {
                s.security_key
                for s in stocks.asset_states
                if s.population_available and "AAPL" in s.security_key.upper()
            }
        )
    )
    if len(chosen) != 1:
        raise ValueError("smoke_requires_unambiguous_aapl_identity")
    investment = InvestmentSelection(
        activation_channel=stocks.activation_channel,
        selection=SubjectSelection(mode="subset", subject_keys=chosen),
    )
    ids = (
        "context.RSP_SPY_REL_LOGRET_63",
        "context.SPY_RET_21",
        "market.spy.realized_volatility.w60",
        "market.cn_510300.normalized_atr.w20",
        "market.cn_510300.amihud_illiquidity.w20",
        "market.cn_510300.realized_volatility.w126",
        "core.total_return.w5",
        "xs.XS008_SAME_MONTH_5Y",
        "xs.XS013_LOW_BETA_FP",
        "xs.XS019_PRICE_DELAY_52W",
    )
    plan = service.resolve(
        ids, investment=investment, start=date(2026, 5, 4), end=date(2026, 6, 30)
    )
    print("Resolved", len(plan.groups), "native data groups", flush=True)
    results = service.materialize(plan)
    summaries = []
    for result in results:
        rows = result.rows()
        valid = rows.loc[rows.value.notna()]
        summaries.append(
            {
                "factor_id": result.entry.factor_id,
                "rows": len(rows),
                "valid": len(valid),
                "missing": rows.missing_reason.value_counts().to_dict(),
                "fingerprint": result.fingerprint,
                "native_channel": result.materialization.context.activation_channel,
                "first_value": None if valid.empty else float(valid.iloc[0].value),
            }
        )
        print(result.entry.factor_id, len(valid), "/", len(rows), flush=True)
    rsp = next(r for r in results if r.entry.factor_id == "context.RSP_SPY_REL_LOGRET_63")
    group = next(g for g in plan.groups if rsp.entry in g.entries)
    inputs = contexts.load_required_inputs(group.context)
    left = inputs.frame("equal_weight_benchmark").set_index("session_date").close_adj
    right = inputs.frame("benchmark_market").set_index("session_date").close_adj
    calendar = pd.DatetimeIndex(inputs.frame("calendar").session_date.unique()).sort_values()
    ratio = np.log(left.reindex(calendar) / right.reindex(calendar))
    expected = ratio - ratio.shift(63)
    observed = rsp.rows().set_index("session_date").value
    np.testing.assert_allclose(
        observed, expected.reindex(observed.index), rtol=1e-10, atol=1e-12, equal_nan=True
    )
    reused = service.materialize(plan)
    assert all(r.materialization.reused for r in reused)
    gaps = {}
    for key in ("context.VIX_LOG_LEVEL", "context.VIX_RV21_VARIANCE_GAP"):
        try:
            service.resolve(
                (key,), investment=investment, start=date(2026, 5, 4), end=date(2026, 6, 30)
            )
        except FactorDataError as error:
            gaps[key] = str(error)
        else:
            raise AssertionError("VIX data availability changed; update S4 acceptance scope")
    report = {
        "status": "passed" if all(s["valid"] for s in summaries) else "data_unavailable",
        "database_access": "read_only_transactions",
        "publication": "local_validation_artifacts_only",
        "compute_release": rsp.materialization.context.contract_version,
        "catalog_release": registry.contract_version,
        "plan": plan.fingerprint,
        "independent_rsp_spy_check": "passed",
        "exact_cache_reuse": True,
        "factors": summaries,
        "deferred_to_s4_by_user": gaps,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    engine.dispose()
    print(report["status"], flush=True)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
