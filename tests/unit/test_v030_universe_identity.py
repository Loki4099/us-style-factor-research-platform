from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from style_rotation.data.universe_identity import canonical_universe_key, membership_universe
from style_rotation.factor.data_access import FactorDataError, native_pool_channel


def test_only_explicit_index_alias_is_bridged_and_absent_target_is_not_replaced():
    source, target = uuid4(), uuid4()
    pool = SimpleNamespace(universe_key="sp500_current_production", universe_definition_id=source)
    assets = SimpleNamespace(universe_id=Mock(return_value=target))
    assert membership_universe(assets, pool) == target
    assets.universe_id.assert_called_once_with("sp500_historical_free_research")
    assets.universe_id.side_effect = ValueError("unified_universe_identity_missing_or_ambiguous")
    with pytest.raises(ValueError, match="identity_missing"):
        membership_universe(assets, pool)
    pool.universe_key = "another_current_production"
    assert membership_universe(assets, pool) == source
    assert canonical_universe_key(pool.universe_key) == pool.universe_key


def test_native_alias_requires_unique_production_channel():
    active = tuple(
        SimpleNamespace(universe_key="sp500_current_production", activation_channel=k)
        for k in ("first", "second")
    )
    pools = SimpleNamespace(list_active=lambda **kwargs: active)
    with pytest.raises(FactorDataError, match="native_factor_pool_not_unique"):
        native_pool_channel(pools, "sp500_historical_free_research", "production_current")
