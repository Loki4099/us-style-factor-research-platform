"""Small executable adapters for the three v0.24 market environments.

The Asset layer supplies operational identity and evidenced trading-state
reason codes.  These adapters translate only those facts that change order
execution.  Economic descriptions such as an ETF's sector or theme never
participate in dispatch.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class MarketExecutionAdapter:
    environment_key: str
    settlement_policy_key: str
    execution_constraint_policy_key: str
    security_sell_delay_sessions: int
    entry_blocking_reason_codes: frozenset[str]
    exit_blocking_reason_codes: frozenset[str]

    def can_enter(self, *, base_tradable: bool, reason_codes: tuple[str, ...]) -> bool:
        return base_tradable and not self.entry_blocking_reason_codes.intersection(
            reason_codes
        )

    def can_exit(self, *, base_tradable: bool, reason_codes: tuple[str, ...]) -> bool:
        return base_tradable and not self.exit_blocking_reason_codes.intersection(
            reason_codes
        )


def us_sp500_stock_v1() -> MarketExecutionAdapter:
    return _us_adapter("us_sp500_stock_v1")


def us_etf_v1() -> MarketExecutionAdapter:
    return _us_adapter("us_etf_v1")


def cn_domestic_equity_etf_v1() -> MarketExecutionAdapter:
    """Ordinary domestic equity-index ETF execution over daily observations.

    A suspension blocks both directions through ``base_tradable=False``.  The
    daily market-state publisher adds the directional reason codes below when
    an opening price limit prevents only one side.  Blocked targets remain
    pending in the shared backtest engine; a later strategy target supersedes
    them.  T+1 is explicit even though weekly/monthly strategies cannot produce
    a second ordinary rebalance on the purchase session.
    """

    return MarketExecutionAdapter(
        environment_key="cn_domestic_equity_etf_v1",
        settlement_policy_key="cn_etf_security_t_plus_one_v1",
        execution_constraint_policy_key=(
            "cn_etf_daily_suspension_and_directional_price_limit_v1"
        ),
        security_sell_delay_sessions=1,
        entry_blocking_reason_codes=frozenset({"cn_price_limit_up_at_open"}),
        exit_blocking_reason_codes=frozenset(
            {
                "cn_price_limit_down_at_open",
                "cn_t1_security_not_sellable",
            }
        ),
    )


def _us_adapter(environment_key: str) -> MarketExecutionAdapter:
    return MarketExecutionAdapter(
        environment_key=environment_key,
        settlement_policy_key="same_session_position_resale_allowed_v1",
        execution_constraint_policy_key="asset_state_bidirectional_v1",
        security_sell_delay_sessions=0,
        entry_blocking_reason_codes=frozenset(),
        exit_blocking_reason_codes=frozenset(),
    )


__all__ = [
    "MarketExecutionAdapter",
    "cn_domestic_equity_etf_v1",
    "us_etf_v1",
    "us_sp500_stock_v1",
]
