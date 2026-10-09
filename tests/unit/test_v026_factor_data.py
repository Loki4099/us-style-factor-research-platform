from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import numpy as np
import pandas as pd
import pytest

from style_rotation.catalog.strategy_framework import InvestmentSelection, SubjectSelection
from style_rotation.data.asset_pool import ActiveAssetPool, AssetPoolValuationViews
from style_rotation.experiment.run_context import RunContextService
from style_rotation.factor.data_access import CatalogFactorDataService, FactorDataError
from style_rotation.factor.library_contracts import FactorRegistry
from style_rotation.factor.materialization import FactorMaterializationService
from tests.unit import test_v024_factor_materialization as fixture

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def system(monkeypatch, tmp_path):
    captured = []
    original = fixture._Boundary

    class Capture(original):
        def __init__(self, pool):
            super().__init__(pool)
            captured.append(pool)

    monkeypatch.setattr(fixture, "_Boundary", Capture)
    bundle = fixture._full_inputs()
    pool = replace(captured[0], universe_key="sp500_historical_free_research")
    frames = {role: bundle.frame(role) for role in bundle.roles}
    # The ETF fixture uses the same governed test prices but has its own pool identity.
    first = pool.asset_states[0]
    etf_pool = replace(
        pool,
        activation_channel="research_etf_fixture",
        universe_key="us_etf_exact20_research",
        asset_pool_revision_id=uuid5(NAMESPACE_URL, "etf-pool"),
        asset_states=(replace(first, security_key="v024:spy", instrument_family="etf"),),
    )

    class Boundary:
        calls = 0
        pools = {pool.activation_channel: pool, etf_pool.activation_channel: etf_pool}

        def resolve(self, *, activation_channel, profile, asset_pool_revision_id=None):
            result = self.pools[activation_channel]
            assert result.profile == profile
            assert (
                asset_pool_revision_id is None
                or asset_pool_revision_id == result.asset_pool_revision_id
            )
            return result

        def list_active(self, *, profile=None):
            return tuple(
                ActiveAssetPool(
                    asset_pool_revision_id=p.asset_pool_revision_id,
                    profile=p.profile,
                    activation_channel=p.activation_channel,
                    universe_key=p.universe_key,
                    membership_mode=p.membership_mode,
                    coverage_start=p.coverage_start,
                    coverage_end=p.coverage_end,
                    available_security_count=len(p.available_security_sids),
                    release_fingerprint=p.release_fingerprint,
                    generation=1,
                    market_keys=("US",),
                    instrument_families=("stock",),
                    currencies=("USD",),
                    calendar_keys=("XNYS",),
                )
                for p in self.pools.values()
            )

        def load_dataset(self, pool, *, role, start=None, end=None, **kwargs):
            self.calls += 1
            frame = frames[role].copy(deep=True)
            column = "session_date" if "session_date" in frame else "observation_date"
            return frame.loc[
                (frame[column].dt.date >= start) & (frame[column].dt.date <= end)
            ].copy()

        def load_valuation_views(self, pool, **kwargs):
            frame = self.load_dataset(pool, role="valuation_market", **kwargs)
            frame = frame.loc[
                frame.security_sid.isin([str(s) for s in pool.available_security_sids])
            ]
            return AssetPoolValuationViews(population=frame, execution=frame.copy())

    boundary = Boundary()
    catalog = FactorRegistry.model_validate_json(
        (ROOT / "v0.26/contracts/registries/factors.v0.26.0.json").read_text(encoding="utf-8")
    ).catalog
    contexts = RunContextService(boundary, project_root=ROOT, data_root=tmp_path)
    publisher = fixture._Publisher()
    materializer = FactorMaterializationService(publisher, factor_root=tmp_path / "factors")
    service = CatalogFactorDataService(
        boundary, contexts, materializer, data_root=tmp_path, catalog=catalog
    )
    investment = InvestmentSelection(
        activation_channel=pool.activation_channel,
        selection=SubjectSelection(mode="all_pool", subject_keys=()),
    )
    sessions = pd.DatetimeIndex(frames["calendar"].session_date)
    return service, boundary, frames, investment, sessions, publisher


def compute(system, ids, *, start_index=1265):
    service, _, _, investment, sessions, _ = system
    plan = service.resolve(
        tuple(ids),
        investment=investment,
        start=sessions[start_index].date(),
        end=sessions[-1].date(),
    )
    return plan, {r.entry.factor_id: r for r in service.materialize(plan)}


def test_relative_return_matches_independent_calculation_and_reuses_cache(system, monkeypatch):
    key = "context.RSP_SPY_REL_LOGRET_63"
    plan, results = compute(system, [key, "context.SPY_RET_21"])
    frame = results[key].rows()
    _, _, source, _, _, publisher = system
    prices = np.log(
        source["equal_weight_benchmark"].close_adj / source["benchmark_market"].close_adj
    )
    expected = prices - prices.shift(63)
    np.testing.assert_allclose(frame.value, expected.iloc[1265:], rtol=1e-12, atol=1e-12)
    count = len(publisher.manifests)

    def forbidden(*args, **kwargs):
        pytest.fail("owned factor hit must not request any input role")

    monkeypatch.setattr(system[0]._contexts, "_load_input_role", forbidden)
    again = system[0].materialize(plan)
    assert all(r.materialization.reused for r in again)
    assert len(publisher.manifests) == count
    assert len(plan.groups) == 1


def test_asset_factor_with_external_benchmark_and_fixed_preset(system):
    ids = [
        "xs.XS008_SAME_MONTH_5Y",
        "xs.XS013_LOW_BETA_FP",
        "xs.XS019_PRICE_DELAY_52W",
        "market.spy.realized_volatility.w60",
        "core.total_return.w5",
    ]
    plan, result = compute(system, ids)
    assert len(plan.groups) == 2
    assert all(r.rows().value.notna().any() for r in result.values())
    preset = result["market.spy.realized_volatility.w60"].rows()
    assert "security_sid" not in preset
    assert preset.session_date.is_unique
    source = system[2]["valuation_market"]
    native_sid = next(
        g.context.available_security_sids[0]
        for g in plan.groups
        if g.context.activation_channel == "research_etf_fixture"
    )
    close = source.loc[source.security_sid == str(native_sid), "close_adj"].reset_index(drop=True)
    expected = np.log(close / close.shift(1)).rolling(60).std(ddof=1) * np.sqrt(252)
    np.testing.assert_allclose(preset.value, expected.iloc[1265:], rtol=1e-10, atol=1e-12)


def test_missing_leg_does_not_drop_sessions_or_shift_63_day_window(system):
    source = system[2]["equal_weight_benchmark"]
    source.loc[1270, "close_adj"] = np.nan
    _, result = compute(system, ["context.RSP_SPY_REL_LOGRET_63"])
    rows = result["context.RSP_SPY_REL_LOGRET_63"].rows()
    assert len(rows) == 135
    assert rows.iloc[5].missing_reason == "missing_input"
    assert rows.iloc[6].missing_reason == "insufficient_history"
    assert rows.iloc[69].value == pytest.approx(
        np.log(source.close_adj.iloc[1334] / system[2]["benchmark_market"].close_adj.iloc[1334])
        - np.log(source.close_adj.iloc[1271] / system[2]["benchmark_market"].close_adj.iloc[1271])
    )


def test_warmup_and_missing_role_are_explicit(system):
    _, result = compute(system, ["context.RSP_SPY_REL_LOGRET_63"], start_index=10)
    assert (
        result["context.RSP_SPY_REL_LOGRET_63"].rows().iloc[0].missing_reason
        == "insufficient_history"
    )
    service, boundary, _, investment, sessions, _ = system
    pool = boundary.pools[investment.activation_channel]
    boundary.pools[investment.activation_channel] = replace(
        pool, bindings=tuple(b for b in pool.bindings if b.dataset_role != "equal_weight_benchmark")
    )
    with pytest.raises(FactorDataError, match="dataset_unavailable"):
        service.resolve(
            ("context.RSP_SPY_REL_LOGRET_63",),
            investment=investment,
            start=sessions[1265].date(),
            end=sessions[-1].date(),
        )


def test_market_known_at_uses_delayed_history_and_no_same_day_cross_market_leak(system):
    frames = system[2]
    frame = frames["equal_weight_benchmark"]
    frame["known_at"] = pd.to_datetime(frame.session_date, utc=True) + pd.Timedelta(hours=21)
    frame.loc[1250, "known_at"] = pd.Timestamp(
        frame.session_date.iloc[1270], tz="UTC"
    ) + pd.Timedelta(hours=23)
    _, result = compute(system, ["context.RSP_SPY_REL_LOGRET_63"])
    rows = result["context.RSP_SPY_REL_LOGRET_63"].rows()
    assert rows.iloc[0].known_at == frame.known_at.iloc[1250]
    # Non-monotone availability must fail closed rather than invent a revision policy.
    # Once the delayed observation is released, later sessions follow native closes.
    later = result["context.RSP_SPY_REL_LOGRET_63"]
    day = pd.Timestamp(system[4][-1])
    decisions = pd.DataFrame(
        {
            "decision_id": ["cn_close", "after_us_close"],
            "cutoff_at": [
                day.tz_localize("UTC") + pd.Timedelta(hours=7),
                day.tz_localize("UTC") + pd.Timedelta(hours=22),
            ],
        }
    )
    aligned = later.align_market(decisions, maximum_age=timedelta(days=10))
    assert pd.Timestamp(aligned.iloc[0].session_date) < day
    assert pd.Timestamp(aligned.iloc[1].session_date) == day


def test_future_change_and_revision_change(system):
    key = "context.RSP_SPY_REL_LOGRET_63"
    _, result = compute(system, [key])
    before = result[key].rows()
    service, boundary, frames, investment, _, _ = system
    frames["equal_weight_benchmark"].loc[1399, "close_adj"] *= 1.1
    pool = boundary.pools[investment.activation_channel]
    boundary.pools[investment.activation_channel] = replace(
        pool,
        bindings=tuple(
            replace(
                b,
                dataset_revision_id=uuid5(NAMESPACE_URL, "rsp-revised"),
                revision_fingerprint="f" * 64,
            )
            if b.dataset_role == "equal_weight_benchmark"
            else b
            for b in pool.bindings
        ),
    )
    _, second = compute(system, [key])
    after = second[key].rows()
    assert result[key].fingerprint != second[key].fingerprint
    np.testing.assert_allclose(before.value.iloc[:-1], after.value.iloc[:-1])
    assert before.value.iloc[-1] != after.value.iloc[-1]


def test_market_result_independent_of_investment_selection_and_staleness(system):
    service, _, _, investment, sessions, _ = system
    key = "context.RSP_SPY_REL_LOGRET_63"
    plan, results = compute(system, [key])
    other = investment.model_copy(update={"activation_channel": "other_investment_pool"})
    same = service.resolve(
        (key,), investment=other, start=sessions[1265].date(), end=sessions[-1].date()
    )
    assert same.fingerprint == plan.fingerprint
    decisions = pd.DataFrame(
        {
            "decision_id": ["before", "stale"],
            "cutoff_at": [
                pd.Timestamp(sessions[1264], tz="UTC"),
                pd.Timestamp(sessions[-1], tz="UTC") + pd.Timedelta(days=20),
            ],
        }
    )
    aligned = results[key].align_market(decisions, maximum_age=timedelta(days=5))
    assert aligned.missing_reason.tolist() == ["source_not_yet_available", "source_stale"]
    assert aligned.value.isna().all()


def test_duplicate_reference_dates_rejected(system):
    frames = system[2]
    frames["equal_weight_benchmark"] = pd.concat(
        [frames["equal_weight_benchmark"], frames["equal_weight_benchmark"].iloc[[1265]]],
        ignore_index=True,
    )
    with pytest.raises(ValueError, match="duplicate_dates"):
        compute(system, ["context.RSP_SPY_REL_LOGRET_63"])


def test_vix_multisource_formula_path_with_governed_fixture(system):
    _, result = compute(system, ["context.VIX_LOG_LEVEL"])
    assert all(r.rows().value.notna().all() for r in result.values())


def test_new_formula_requires_matching_compute_release(system, monkeypatch):
    monkeypatch.delitem(system[0]._definitions, "context.vix_spy_annualized_variance_gap.w21")
    with pytest.raises(FactorDataError, match="catalog_formula_not_in_compute_release"):
        compute(system, ["context.vix_spy_annualized_variance_gap.w21"])
    with pytest.raises(FactorDataError, match="factor_not_selectable"):
        compute(system, ["context.VIX_RV21_VARIANCE_GAP"])
