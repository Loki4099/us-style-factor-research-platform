from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pandas as pd
import pytest

from style_rotation.data.asset_adoption import market_coordinates_equal
from style_rotation.data.asset_pool import AssetPoolDatasetBinding
from style_rotation.data.vix_binding import reference_facts_equal
from style_rotation.experiment.compatibility_dependencies import (
    compatibility_dependencies,
)
from style_rotation.product.management import _dated_symbols


def prices():
    frame = pd.DataFrame(
        {
            "session_date": pd.date_range("2026-09-01", periods=4),
            "security_sid": "s",
            "listing_sid": "l",
            "close_as_traded": [10.0, 11.0, 12.0, 13.0],
            "volume_provider_split_normalized": 100.0,
            "cash_dividend": 0.0,
            "capital_gain_distribution": 0.0,
            "split_ratio": 0.0,
        }
    )
    for c in ("open_adj", "high_adj", "low_adj", "close_adj"):
        frame[c] = frame.close_as_traded * 0.8
    return frame


def test_price_rebase_preserves_actual_facts_without_discarding_fresh_rows():
    old = prices()
    fresh = old.iloc[1:].copy()
    for c in ("open_adj", "high_adj", "low_adj", "close_adj"):
        fresh[c] *= 1.032
    assert market_coordinates_equal(old.iloc[1:], fresh)
    assert not market_coordinates_equal(old, fresh)
    assert old.close_adj.iloc[0] == 8.0


@pytest.mark.parametrize(
    "column",
    [
        "close_as_traded",
        "volume_provider_split_normalized",
        "cash_dividend",
        "capital_gain_distribution",
        "split_ratio",
        "high_adj",
        "close_adj",
    ],
)
def test_real_corrections_are_not_hidden_by_coordinate_alignment(column):
    old = prices()
    fresh = old.copy()
    fresh.loc[1, column] += 0.01
    assert not market_coordinates_equal(old, fresh)


def test_missing_or_invalid_adjusted_fields_do_not_pass():
    old = prices()
    assert not market_coordinates_equal(old, old.drop(columns="split_ratio"))
    assert not market_coordinates_equal(old, old.assign(close_adj=float("nan")))


def test_vix_observation_only_change_is_equal_but_availability_or_values_are_not():
    a = pd.DataFrame(
        {
            "series_key": ["vix_daily"],
            "session_date": [pd.Timestamp("2026-10-02")],
            "close_reference": [22.0],
            "known_at": [pd.Timestamp("2026-10-03", tz="UTC")],
            "source_as_of_at": [pd.Timestamp("2026-10-04", tz="UTC")],
        }
    )
    assert reference_facts_equal(a, a.assign(source_as_of_at=pd.Timestamp("2026-10-06", tz="UTC")))
    assert not reference_facts_equal(a, a.assign(known_at=pd.Timestamp("2026-10-04", tz="UTC")))
    assert not reference_facts_equal(a, a.assign(close_reference=22.1))
    assert not reference_facts_equal(a, a.assign(series_key="another"))


def pool():
    now = datetime(2026, 10, 3, tzinfo=UTC)
    bindings = tuple(
        AssetPoolDatasetBinding(
            r, "reference", r, uuid4(), "a" * 64, uuid4(), date(2000, 1, 1), date(2026, 10, 2), now
        )
        for r in ("calendar", "benchmark_market", "implied_volatility")
    )
    p = SimpleNamespace(
        membership_mode="historical_membership",
        knowledge_cutoff_at=now,
        profile="research_backtest",
        activation_channel="us",
        universe_definition_id=uuid4(),
        universe_key="sp500",
        bindings=bindings,
        asset_states=(),
        lifecycle_events=(),
    )
    p.binding = lambda r: next(b for b in p.bindings if b.dataset_role == r)
    return p


def test_irrelevant_vix_and_pool_clock_do_not_change_consumed_dependencies():
    p = pool()
    roles = {"calendar", "benchmark_market"}
    before = compatibility_dependencies(p, roles=roles)
    used_vix = compatibility_dependencies(p, roles=roles | {"implied_volatility"})
    p.knowledge_cutoff_at += timedelta(days=1)
    p.bindings = tuple(
        replace(b, dataset_revision_id=uuid4(), knowledge_cutoff_at=p.knowledge_cutoff_at)
        if b.dataset_role == "implied_volatility"
        else b
        for b in p.bindings
    )
    assert compatibility_dependencies(p, roles=roles) == before
    assert compatibility_dependencies(p, roles=roles | {"implied_volatility"}) != used_vix
    p.bindings = tuple(
        replace(b, dataset_revision_id=uuid4()) if b.dataset_role == "benchmark_market" else b
        for b in p.bindings
    )
    assert compatibility_dependencies(p, roles=roles) != before


def test_display_symbol_requires_date_predicate_and_unique_identity():
    class Connection:
        def execute(self, stmt):
            query = str(stmt)
            assert (
                "valid_from" in query
                and "valid_to" in query
                and "provider_symbol" in str(stmt.compile().params)
            )
            return [("s", "BE"), ("s", "BE"), ("ambiguous", "A"), ("ambiguous", "B")]

    result = _dated_symbols(Connection(), [{"security_sid": "s"}], date(2026, 10, 2))
    assert result == {"s": "BE"}


def test_exact_numeric_values_survive_integer_float_storage_difference():
    old = prices()
    fresh = old.copy()
    fresh["volume_provider_split_normalized"] = fresh.volume_provider_split_normalized.astype(int)
    fresh["capital_gain_distribution"] = fresh.capital_gain_distribution.astype(int)
    assert market_coordinates_equal(old, fresh)
    fresh.loc[0, "volume_provider_split_normalized"] += 1
    assert not market_coordinates_equal(old, fresh)
