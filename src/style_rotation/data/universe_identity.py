"""Explicit legacy identity bridge; never infer equivalence from member overlap.

The existing historical S&P identity owns the canonical membership evidence.
Immutable legacy releases and references retain their original identities.
"""


def canonical_universe_key(key: str) -> str:
    return {
        "sp500_current_production": "sp500_historical_free_research",
    }.get(key, key)


def membership_universe(assets, pool):
    key = canonical_universe_key(pool.universe_key)
    if key == pool.universe_key:
        return pool.universe_definition_id
    return assets.universe_id(key)


DATED_MEMBERSHIP_MODES = frozenset(
    {
        "historical_membership",
        "current_snapshot",
        "reconstructed",
        "pit",
        "fixed_research_selection",
    }
)
