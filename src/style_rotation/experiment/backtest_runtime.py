"""Daily self-financing v0.24 backtest over exact Strategy targets."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal
from time import perf_counter

import numpy as np
import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetRuntimeScope
from style_rotation.data.reserve import AvailableRate, calculate_reserve_intervals
from style_rotation.experiment.execution_constraints import (
    ExecutionConstraintIndex,
    ExecutionConstraintInvariantError,
    build_execution_constraint_index,
    can_enter,
    can_exit,
    can_value_holding,
    has_frozen_evidence,
    has_trade_restriction_evidence,
    has_unknown_status_evidence,
    is_tradable,
)
from style_rotation.experiment.market_environment import require_market_execution_environment
from style_rotation.experiment.run_context import (
    ResolvedRunContext,
    ResolvedRunInputs,
)
from style_rotation.strategy.defense import RelativeStrengthDefenseResult
from style_rotation.strategy.market_timing import TimingTargetDecision
from style_rotation.strategy.runtime import StrategyRuntimeResult, StrategyTargetDecision
from style_rotation.strategy.target_plan import InvestmentTargetPlan
from style_rotation.strategy.timing_runtime import (
    MarketTimingOverlayResult,
    build_market_timing_overlay,
    common_execution_sessions,
)

_EPOCH_DAY = date(1970, 1, 1)


class BacktestRuntimeError(ValueError):
    """The frozen market path cannot execute or value an exact Strategy target."""


@dataclass(frozen=True, slots=True)
class BacktestRunRequest:
    experiment_run_id: uuid.UUID
    cost_profile_key: str

    def __post_init__(self) -> None:
        if not self.cost_profile_key.strip():
            raise BacktestRuntimeError("backtest_cost_profile_is_blank")


@dataclass(frozen=True, slots=True)
class BacktestExecutionStats:
    session_count: int
    decision_count: int
    trade_count: int
    unique_traded_security_count: int
    input_panel_reused: bool
    gross_path_reused: bool
    identity_seconds: float
    panel_seconds: float
    simulation_seconds: float
    cost_application_seconds: float


@dataclass(frozen=True, slots=True)
class BacktestRuntimeResult:
    result_id: uuid.UUID
    result_fingerprint: str
    request: BacktestRunRequest
    strategy: StrategyRuntimeResult
    daily_path: pd.DataFrame
    trades: pd.DataFrame
    stats: BacktestExecutionStats
    holdings: pd.DataFrame = field(default_factory=pd.DataFrame)
    reused: bool = False


_BacktestContextIndex = ExecutionConstraintIndex


@dataclass(frozen=True, slots=True)
class _SecurityPriceSeries:
    session_days: np.ndarray
    open_adj: np.ndarray
    close_adj: np.ndarray
    close_as_traded: np.ndarray | None
    open_as_traded: np.ndarray | None = None


@dataclass(frozen=True, slots=True)
class _MarketPriceIndex:
    by_security: dict[str, _SecurityPriceSeries]


class BacktestRuntime:
    """Simulate held assets only; an unheld universe member needs no daily bar."""

    def __init__(self) -> None:
        self._cache: dict[str, BacktestRuntimeResult] = {}
        self._market_panels: dict[str, _MarketPriceIndex] = {}
        self._benchmark_panels: dict[str, _SecurityPriceSeries] = {}
        self._gross_simulations: dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]] = {}
        self._result_keys_by_context: dict[str, set[str]] = {}
        self._panel_keys_by_context: dict[str, set[str]] = {}
        self._gross_keys_by_context: dict[str, set[str]] = {}

    def run(
        self,
        inputs: ResolvedRunInputs,
        strategy: StrategyRuntimeResult,
        request: BacktestRunRequest,
        defense: RelativeStrengthDefenseResult | None = None,
        *,
        timing: MarketTimingOverlayResult | None = None,
    ) -> BacktestRuntimeResult:
        identity_started = perf_counter()
        context = inputs.context
        if timing is not None:
            if defense is not None or strategy.request.defense_variant_key != "none":
                raise BacktestRuntimeError("backtest_timing_conflicts_with_other_defense")
            if (
                timing.run_context_id != context.run_context_id
                or timing.parent_target_id != strategy.target_dataset_id
                or timing.parent_target_fingerprint != strategy.target_fingerprint
                or timing.calendar_revision_id != context.binding("calendar").dataset_revision_id
            ):
                raise BacktestRuntimeError("backtest_timing_parent_or_calendar_binding_differs")
            calendar = common_execution_sessions(inputs)
            next_sessions = dict(zip(calendar[:-1], calendar[1:], strict=True))
            sids = {str(sid) for sid in context.available_security_sids}
            for decision in timing.decisions:
                if next_sessions.get(decision.decision_session) != decision.execution_session:
                    raise BacktestRuntimeError("backtest_timing_execution_is_not_next_session")
                if not {sid for sid, _ in decision.target.asset_weights} <= sids:
                    raise BacktestRuntimeError("backtest_timing_target_escapes_asset_selection")
            expected = build_market_timing_overlay(inputs, strategy, timing.stream, timing.method)
            if expected.fingerprint != timing.fingerprint:
                raise BacktestRuntimeError("backtest_timing_target_differs_from_bound_rule")
        if not context.factor_dataset_ids or strategy.run_context_id != context.run_context_id:
            raise BacktestRuntimeError("backtest_run_context_differs_from_strategy")
        if (defense is None) != (strategy.request.defense_variant_key == "none"):
            raise BacktestRuntimeError("backtest_defense_binding_differs_from_strategy")
        if (
            defense is not None
            and defense.defense_variant_key != strategy.request.defense_variant_key
        ):
            raise BacktestRuntimeError("backtest_defense_identity_differs_from_strategy")
        methods = current_research_method_registry()
        environment = methods.market_environment(context.market_execution_environment_key)
        benchmark_role = environment.benchmark_dataset_role
        reserve_policy = (
            None
            if defense is None
            else methods.defense_allocation(defense.defense_variant_key).reserve_balance
        )
        if reserve_policy is not None and reserve_policy.currency not in context.currencies:
            raise BacktestRuntimeError("backtest_reserve_currency_differs_from_environment")
        reserve_role = (
            None if reserve_policy is None else reserve_policy.accrual_policy.dataset_role
        )
        cost_bps = _cost_basis_points(request.cost_profile_key)
        identity = {
            "schema": "migratory_bird.backtest_result.v0.24",
            "contract_release_sha256": context.contract_release_sha256,
            "asset_pool_revision_id": context.asset_pool_revision_id,
            "factor_dataset_ids": context.factor_dataset_ids,
            "signal_fingerprints": (strategy.signal_materialization_id,),
            "training_context_id": strategy.source_training_context_id,
            "model_definition_and_preset": strategy.source_model_request,
            "strategy_definition_and_preset": strategy.strategy_id,
            "defense_definition_and_factor": (
                None
                if defense is None
                else (
                    defense.defense_variant_key,
                    defense.source_factor_definition_id,
                    defense.source_factor_materialization_id,
                    defense.result_fingerprint,
                )
            ),
            "decision_schedule_id": strategy.schedule.schedule_id,
            "resolved_window": context.window.identity_document(),
            "benchmark_data_binding_id": context.binding(benchmark_role).dataset_revision_id,
            "cost_profile_key": request.cost_profile_key,
            "reserve_rate_data_binding_id": (
                None if reserve_role is None else context.binding(reserve_role).dataset_revision_id
            ),
            "lifecycle_evidence_fingerprints": tuple(
                item.evidence_fingerprint for item in context.lifecycle_events
            ),
            "strategy_target_dataset_id": strategy.target_dataset_id,
            "experiment_run_id": request.experiment_run_id,
        }
        if timing is not None:
            identity["schema"] = "migratory_bird.timing_backtest_result.v1"
            identity["market_timing_target_fingerprint"] = timing.fingerprint
        fingerprint = sha256_hexdigest(identity)
        identity_seconds = perf_counter() - identity_started
        self._result_keys_by_context.setdefault(context.run_context_id, set()).add(fingerprint)
        cached = self._cache.get(fingerprint)
        if cached is not None:
            return replace(
                cached,
                reused=True,
                daily_path=cached.daily_path.copy(deep=True),
                trades=cached.trades.copy(deep=True),
                holdings=cached.holdings.copy(deep=True),
            )
        panel_started = perf_counter()
        sessions = _result_sessions(
            inputs._frame_view("calendar"), context=context, strategy=strategy
        )
        panel_key = sha256_hexdigest(
            {
                "run_context_id": context.run_context_id,
                "valuation_revision_id": context.binding("valuation_market").dataset_revision_id,
                "benchmark_revision_id": context.binding(benchmark_role).dataset_revision_id,
                "resolved_window": context.window.identity_document(),
            }
        )
        market = self._market_panels.get(panel_key)
        benchmark = self._benchmark_panels.get(panel_key)
        panel_reused = market is not None and benchmark is not None
        if market is None or benchmark is None:
            market = _market_panel(inputs._execution_market_view())
            benchmark = _benchmark_panel(inputs._frame_view(benchmark_role))
            self._market_panels[panel_key] = market
            self._benchmark_panels[panel_key] = benchmark
        self._panel_keys_by_context.setdefault(context.run_context_id, set()).add(panel_key)
        panel_seconds = perf_counter() - panel_started
        result_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            (
                f"migratorybird:timing-backtest-result:v1:{fingerprint}"
                if timing is not None
                else f"migratorybird:v0.24:backtest-result:{fingerprint}"
            ),
        )
        gross_identity_started = perf_counter()
        gross_identity = {
            "schema": "migratory_bird.cost_neutral_backtest_trace.v0.24",
            "run_context_id": context.run_context_id,
            "strategy_target_dataset_id": strategy.target_dataset_id,
            "strategy_target_fingerprint": strategy.target_fingerprint,
            "defense_result_fingerprint": (None if defense is None else defense.result_fingerprint),
            "result_sessions": sessions,
        }
        if timing is not None:
            gross_identity["market_timing_target_fingerprint"] = timing.fingerprint
        gross_key = sha256_hexdigest(gross_identity)
        identity_seconds += perf_counter() - gross_identity_started
        self._gross_keys_by_context.setdefault(context.run_context_id, set()).add(gross_key)
        cached_gross = self._gross_simulations.get(gross_key)
        gross_path_reused = cached_gross is not None
        simulation_seconds = 0.0
        if cached_gross is None:
            simulation_started = perf_counter()
            base_path, base_trades, base_holdings = _simulate(
                context=context,
                strategy=strategy,
                sessions=sessions,
                market=market,
                benchmark=benchmark,
                cost_bps=0.0,
                experiment_run_id=request.experiment_run_id,
                defense=defense,
                reserve_rates=(
                    None
                    if reserve_policy is None or reserve_role is None
                    else _reserve_rates(
                        inputs._frame_view(reserve_role),
                        series_key=reserve_policy.accrual_policy.series_key,
                    )
                ),
                settlement_currency=context.currencies[0],
                timing=timing,
            )
            simulation_seconds = perf_counter() - simulation_started
            self._gross_simulations[gross_key] = (
                base_path.copy(deep=True),
                base_trades.copy(deep=True),
                base_holdings.copy(deep=True),
            )
        else:
            base_path, base_trades, base_holdings = cached_gross
            base_path = base_path.copy(deep=True)
            base_trades = base_trades.copy(deep=True)
            base_holdings = base_holdings.copy(deep=True)
        base_path["experiment_run_id"] = str(request.experiment_run_id)
        if not base_trades.empty:
            base_trades["experiment_run_id"] = str(request.experiment_run_id)
        if not base_holdings.empty:
            base_holdings["experiment_run_id"] = str(request.experiment_run_id)
        cost_started = perf_counter()
        daily_path = _apply_cost_profile(
            base_path,
            cost_bps=cost_bps,
            experiment_run_id=request.experiment_run_id,
            strategy_target_id=strategy.target_dataset_id,
        )
        cost_application_seconds = perf_counter() - cost_started
        trades = base_trades
        result = BacktestRuntimeResult(
            result_id=result_id,
            result_fingerprint=fingerprint,
            request=request,
            strategy=strategy,
            daily_path=daily_path,
            trades=trades,
            holdings=base_holdings,
            stats=BacktestExecutionStats(
                session_count=len(daily_path),
                decision_count=len(strategy.decisions if timing is None else timing.decisions),
                trade_count=len(trades),
                unique_traded_security_count=trades["security_sid"].nunique()
                if not trades.empty
                else 0,
                input_panel_reused=panel_reused,
                gross_path_reused=gross_path_reused,
                identity_seconds=identity_seconds,
                panel_seconds=panel_seconds,
                simulation_seconds=simulation_seconds,
                cost_application_seconds=cost_application_seconds,
            ),
        )
        self._cache[fingerprint] = result
        return replace(
            result,
            daily_path=result.daily_path.copy(deep=True),
            trades=result.trades.copy(deep=True),
            holdings=result.holdings.copy(deep=True),
        )

    def evict_run_context(self, run_context_id: str) -> bool:
        """Release cost branches, price axes, and gross paths owned by one task."""

        removed = False
        for key in self._result_keys_by_context.pop(run_context_id, ()):
            removed = self._cache.pop(key, None) is not None or removed
        for key in self._panel_keys_by_context.pop(run_context_id, ()):
            removed = self._market_panels.pop(key, None) is not None or removed
            removed = self._benchmark_panels.pop(key, None) is not None or removed
        for key in self._gross_keys_by_context.pop(run_context_id, ()):
            removed = self._gross_simulations.pop(key, None) is not None or removed
        return removed


def _cost_basis_points(profile_key: str) -> float:
    matches = tuple(
        item
        for item in current_research_method_registry().backtest_policy.cost_profiles
        if item.profile_key == profile_key
    )
    if len(matches) != 1:
        raise BacktestRuntimeError(f"backtest_cost_profile_is_unknown:{profile_key}")
    return float(matches[0].basis_points_per_side)


def _apply_cost_profile(
    gross_path: pd.DataFrame,
    *,
    cost_bps: float,
    experiment_run_id: uuid.UUID,
    strategy_target_id: uuid.UUID,
) -> pd.DataFrame:
    result = gross_path.copy(deep=True)
    cost = result["gross_traded_fraction"].to_numpy(dtype=np.float64) * (cost_bps / 10_000.0)
    if not np.isfinite(cost).all() or bool((cost < 0).any()) or bool((cost >= 1).any()):
        raise BacktestRuntimeError("backtest_transaction_cost_is_invalid")
    result["transaction_cost_fraction"] = cost
    result["net_nav"] = result["gross_nav"].to_numpy(dtype=np.float64) * np.cumprod(1.0 - cost)
    _validate_result(
        result,
        expected_id=experiment_run_id,
        expected_strategy_target_id=strategy_target_id,
    )
    return result


def _result_sessions(
    calendar: pd.DataFrame,
    *,
    context: ResolvedRunContext,
    strategy: StrategyRuntimeResult | None,
) -> tuple[date, ...]:
    required = {"calendar_key", "session_date"}
    if not required.issubset(calendar.columns):
        raise BacktestRuntimeError("backtest_calendar_schema_is_incomplete")
    frame = calendar.loc[calendar["calendar_key"].astype(str).isin(context.calendar_keys)].copy()
    frame["session_date"] = pd.to_datetime(frame["session_date"], errors="raise").dt.date
    if frame.duplicated(["calendar_key", "session_date"]).any():
        raise BacktestRuntimeError("backtest_calendar_primary_key_is_duplicated")
    counts = frame.groupby("session_date", sort=True)["calendar_key"].nunique()
    # Legacy contexts may carry an initial cash-only session before their first
    # prediction. Preserve that baseline; holiday requests align to the admitted day.
    baseline = context.window.requested_start
    result_start = (
        baseline
        if baseline in counts.index and counts.loc[baseline] == len(context.calendar_keys)
        else context.window.first_decision_session
    )
    common = tuple(
        session
        for session, count in counts.items()
        if count == len(context.calendar_keys)
        and result_start <= session <= context.window.result_end_session
    )
    if (
        not common
        or common[0] != result_start
        or context.window.first_decision_session not in common
        or common[-1] != context.window.result_end_session
    ):
        raise BacktestRuntimeError("backtest_result_window_is_not_covered_by_calendar")
    return common


def _market_panel(frame: pd.DataFrame) -> _MarketPriceIndex:
    required = {"security_sid", "session_date", "open_adj", "close_adj"}
    if not required.issubset(frame.columns):
        raise BacktestRuntimeError("backtest_market_schema_is_incomplete")
    optional = {"close_as_traded", "open_as_traded"} & set(frame.columns)
    panel = frame.loc[:, sorted(required | optional)].copy()
    panel["security_sid"] = panel["security_sid"].astype(str)
    panel["session_date"] = pd.to_datetime(panel["session_date"], errors="raise").dt.normalize()
    panel["open_adj"] = pd.to_numeric(panel["open_adj"], errors="raise").astype(float)
    panel["close_adj"] = pd.to_numeric(panel["close_adj"], errors="raise").astype(float)
    if "close_as_traded" in panel:
        panel["close_as_traded"] = pd.to_numeric(panel["close_as_traded"], errors="raise").astype(
            float
        )
    numeric_fields = ["open_adj", "close_adj"]
    if "close_as_traded" in panel:
        numeric_fields.append("close_as_traded")
    numeric = panel[numeric_fields].to_numpy(dtype=np.float64)
    if not np.isfinite(numeric).all() or bool((numeric <= 0).any()):
        raise BacktestRuntimeError("backtest_market_price_is_invalid")
    panel = panel.sort_values(["security_sid", "session_date"], kind="mergesort")
    security_sids = panel["security_sid"].to_numpy(dtype=object)
    session_days = panel["session_date"].to_numpy(dtype="datetime64[D]").astype(np.int64)
    if len(panel) > 1:
        duplicated = (security_sids[1:] == security_sids[:-1]) & (
            session_days[1:] == session_days[:-1]
        )
        if bool(duplicated.any()):
            raise BacktestRuntimeError("backtest_market_security_session_is_duplicated")
    open_adj = panel["open_adj"].to_numpy(dtype=np.float64)
    close_adj = panel["close_adj"].to_numpy(dtype=np.float64)
    # The fallback is an algebraic raw OHLC ratio for old canonical files;
    # distribution-aware intake now stores the physical open explicitly.
    open_as_traded = (
        panel["open_as_traded"].to_numpy(dtype=np.float64) if "open_as_traded" in panel
        else (open_adj / close_adj * panel["close_as_traded"].to_numpy(dtype=np.float64)
              if "close_as_traded" in panel else None)
    )
    if open_as_traded is not None and "close_as_traded" in panel:
        fallback = open_adj / close_adj * panel["close_as_traded"].to_numpy(dtype=np.float64)
        open_as_traded = np.where(np.isfinite(open_as_traded), open_as_traded, fallback)
    close_as_traded = (
        panel["close_as_traded"].to_numpy(dtype=np.float64) if "close_as_traded" in panel else None
    )
    if not len(panel):
        return _MarketPriceIndex({})
    boundaries = np.flatnonzero(security_sids[1:] != security_sids[:-1]) + 1
    starts = np.concatenate((np.array([0]), boundaries))
    ends = np.concatenate((boundaries, np.array([len(panel)])))
    by_security: dict[str, _SecurityPriceSeries] = {}
    for start, end in zip(starts, ends, strict=True):
        by_security[str(security_sids[start])] = _SecurityPriceSeries(
            session_days=session_days[start:end].copy(),
            open_adj=open_adj[start:end].copy(),
            close_adj=close_adj[start:end].copy(),
            open_as_traded=(None if open_as_traded is None else open_as_traded[start:end].copy()),
            close_as_traded=(
                None if close_as_traded is None else close_as_traded[start:end].copy()
            ),
        )
    return _MarketPriceIndex(by_security)


def _benchmark_panel(frame: pd.DataFrame) -> _SecurityPriceSeries:
    panel = _market_panel(frame)
    available = set(panel.by_security)
    if len(available) != 1:
        raise BacktestRuntimeError("backtest_benchmark_cannot_be_resolved_exactly_once")
    selected = next(iter(available))
    return panel.by_security[selected]


def _simulate(
    *,
    context: ResolvedRunContext,
    strategy: StrategyRuntimeResult | None,
    sessions: tuple[date, ...],
    market: _MarketPriceIndex,
    benchmark: _SecurityPriceSeries,
    cost_bps: float,
    experiment_run_id: uuid.UUID,
    defense: RelativeStrengthDefenseResult | None,
    reserve_rates: tuple[AvailableRate, ...] | None,
    settlement_currency: str,
    timing: MarketTimingOverlayResult | None = None,
    target_plan: InvestmentTargetPlan | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    if target_plan is not None and (
        strategy is not None or timing is not None or defense is not None
    ):
        raise BacktestRuntimeError("composed_target_conflicts_with_other_strategies")
    if target_plan is None and strategy is None:
        raise BacktestRuntimeError("backtest_target_source_missing")
    if target_plan is not None:
        target_id = target_plan.target_id
    else:
        assert strategy is not None
        target_id = strategy.target_dataset_id
    context_index = _index_context(context)
    from style_rotation.experiment.distribution_accounting import (
        events_for, open_entitlements, execution_target as distribution_target, close_entitlements,
    )
    distributions = events_for(context)
    pending_distributions = ()
    from style_rotation.experiment.cash_receivable import (
        CashReceivable, applies as is_receivable, open_receivables, funded_target,
    )
    receivable_events = tuple(e for e in context.lifecycle_events if is_receivable(e))
    pending_cash = ()
    last_strategy_targets = {}
    physical_price = lambda sid, day, field: _price(market, sid, day, field)
    prior_physical_price = lambda sid, day, field: _price_on_or_before(market, sid, day, field)
    decision_by_execution = (
        {item.execution_session: item for item in strategy.decisions}
        if timing is None and strategy is not None
        else {}
    )
    timing_by_execution = (
        {item.execution_session: item for item in target_plan.decisions}
        if target_plan is not None
        else {}
        if timing is None
        else {item.execution_session: item for item in timing.decisions}
    )
    timing_by_close = (
        {} if timing is None else {e.observation.session_date: e for e in timing.stream.events}
    )
    pending_timing_decision: TimingTargetDecision | None = None
    latest_timing_decision: TimingTargetDecision | None = None
    defense_by_execution = (
        {} if defense is None else {item.execution_date: item for item in defense.decisions}
    )
    reserve_by_end = _reserve_factors(reserve_rates, sessions=sessions)
    close_weights: dict[str, float] = {}
    reserve_weight = 1.0
    gross_nav = 1.0
    net_nav = 1.0
    benchmark_nav = 1.0
    previous_session: date | None = None
    path_rows: list[dict[str, object]] = []
    trade_rows: list[dict[str, object]] = []
    holding_rows: list[dict[str, object]] = []
    rate = cost_bps / 10_000.0
    target_risk_weight = 1.0
    pending_strategy_decision: StrategyTargetDecision | None = None
    if defense is not None:
        prior_defense = tuple(
            item for item in defense.decisions if item.execution_date <= sessions[0]
        )
        if prior_defense:
            target_risk_weight = float(prior_defense[-1].target_risk_budget)
    for session in sessions:
        if check_cancelled is not None:
            check_cancelled()
        prior_gross = gross_nav
        prior_net = net_nav
        constraint_reasons: list[str] = []
        unknown_held = tuple(
            sid
            for sid, weight in close_weights.items()
            if weight > 0 and has_unknown_status_evidence(context_index, sid, session)
        )
        if unknown_held:
            constraint_reasons.append("unverified_trading_status_orders_blocked")
            if any(not _has_market_price(market, sid, session) for sid in unknown_held):
                constraint_reasons.append("missing_price_last_valuation_carried")
        if previous_session is None:
            open_notionals: dict[str, float] = {}
            reserve_open = reserve_weight
        else:
            open_notionals = {}
            for security_sid, weight in close_weights.items():
                if weight <= 0:
                    continue
                if any(str(e.security_sid) == security_sid and e.effective_session == session
                       for e in receivable_events):
                    continue
                if can_value_holding(context_index, security_sid, session) and _has_market_price(
                    market, security_sid, session
                ):
                    open_notionals[security_sid] = (
                        weight
                        * _price(market, security_sid, session, "open_adj")
                        / _price_on_or_before(
                            market,
                            security_sid,
                            previous_session,
                            "close_adj",
                        )
                    )
                elif _is_removed_member_temporary_market_gap(
                    context_index, market, security_sid, session
                ):
                    open_notionals[security_sid] = weight
                    constraint_reasons.append("removed_member_temporary_missing_market_bar")
                else:
                    _require_valuation_hold_evidence(context, security_sid, session, context_index)
                    open_notionals[security_sid] = weight
            reserve_factor, reserve_staleness, reserve_quality = reserve_by_end.get(
                session,
                (1.0, None, "not_bound"),
            )
            reserve_open = reserve_weight * reserve_factor
        if previous_session is None:
            reserve_staleness = None
            reserve_quality = "not_applicable"
        if distributions or pending_distributions:
            pending_distributions = open_entitlements(
                events=distributions, session=session, previous_session=previous_session,
                close_weights=close_weights, open_notionals=open_notionals,
                pending=pending_distributions, price=physical_price, prior_price=prior_physical_price,
            )
        if receivable_events or pending_cash:
            pending_cash, reserve_open = open_receivables(
                events=receivable_events, pending=pending_cash, session=session,
                close_weights=close_weights, open_notionals=open_notionals,
                reserve_open=reserve_open,
                prior_close=lambda sid, day: _price(market, sid, day, "close_as_traded"),
                currency=settlement_currency,
            )
        receivable_open = sum(l.value for l in pending_cash)
        overnight_factor = sum(open_notionals.values(), reserve_open + receivable_open)
        if not np.isfinite(overnight_factor) or overnight_factor <= 0:
            raise BacktestRuntimeError("backtest_overnight_factor_is_invalid")
        pretrade_weights = {
            security_sid: notional / overnight_factor
            for security_sid, notional in open_notionals.items()
        }
        pretrade_reserve = reserve_open / overnight_factor
        receivable_weight = receivable_open / overnight_factor
        new_strategy_decision = decision_by_execution.get(session)
        if new_strategy_decision is not None:
            # A new strategy target is the sole expiry event for every unfilled
            # order belonging to the previous target.
            pending_strategy_decision = new_strategy_decision
        strategy_decision = pending_strategy_decision
        defense_decision = defense_by_execution.get(session)
        if defense_decision is not None:
            target_risk_weight = float(defense_decision.target_risk_budget)
        buys = sells = gross_traded = one_way = 0.0
        shortfall_count = 0
        event_decision_session: date | None = None
        new_timing_decision = timing_by_execution.get(session)
        if new_timing_decision is not None:
            pending_timing_decision = new_timing_decision
            latest_timing_decision = new_timing_decision
            target_risk_weight = float(1 - new_timing_decision.target.cash_weight)
        executing_timing_decision = pending_timing_decision
        if pending_timing_decision is not None:
            target, shortfall_count, reasons = _timing_execution_target(
                context=context,
                market=market,
                session=session,
                decision=pending_timing_decision,
                pretrade_weights=pretrade_weights,
                context_index=context_index,
            )
            constraint_reasons.extend(reasons)
            event_decision_session = pending_timing_decision.decision_session
            if not any(reason.startswith("pending_") for reason in reasons):
                pending_timing_decision = None
        elif strategy_decision is not None:
            target, shortfall_count, reasons = _strategy_execution_target(
                context=context,
                market=market,
                session=session,
                decision=strategy_decision,
                pretrade_weights=pretrade_weights,
                target_risk_weight=target_risk_weight,
                context_index=context_index,
            )
            constraint_reasons.extend(reasons)
            event_decision_session = strategy_decision.decision_session
            if not any(reason.startswith("pending_") for reason in reasons):
                pending_strategy_decision = None
        elif defense_decision is not None:
            target, reasons = _defense_execution_target(
                context=context,
                market=market,
                session=session,
                pretrade_weights=pretrade_weights,
                target_risk_weight=target_risk_weight,
                context_index=context_index,
            )
            constraint_reasons.extend(reasons)
            event_decision_session = defense_decision.signal_date
        else:
            target = None
        if target is not None:
            last_strategy_targets = dict(target)
        if pending_distributions:
            intended_target = None if target is None else dict(target)
            target, pending_distributions, distribution_reasons = distribution_target(
                session=session, lots=pending_distributions, overnight_factor=overnight_factor,
                pretrade_weights=pretrade_weights, target=target,
                last_targets=last_strategy_targets,
                can_sell=lambda sid, day: can_exit(context_index, sid, day)
                    and _has_market_price(market, sid, day),
            )
            constraint_reasons.extend(distribution_reasons)
            if intended_target is not None and any(
                abs(target.get(sid, 0.0) - intended_target.get(sid, 0.0)) > 1e-12
                for sid in set(target) | set(intended_target)
            ):
                # Unreceived rights may prevent both a sale and the buys it funds.
                # Keep the original decision pending until legally executable.
                if executing_timing_decision is not None:
                    pending_timing_decision = executing_timing_decision
                elif strategy_decision is not None:
                    pending_strategy_decision = strategy_decision
        target, funding_pending = funded_target(target, pretrade_weights, receivable_weight)
        if funding_pending:
            constraint_reasons.append("pending_cash_receivable_unavailable_for_purchase")
            if executing_timing_decision is not None:
                pending_timing_decision = executing_timing_decision
            elif strategy_decision is not None:
                pending_strategy_decision = strategy_decision
        if pending_cash:
            constraint_reasons.append("cash_receivable_pending_receipt")
        if target is not None:
            all_sids = set(pretrade_weights) | set(target)
            changes = {
                security_sid: target.get(security_sid, 0.0)
                - pretrade_weights.get(security_sid, 0.0)
                for security_sid in all_sids
            }
            buys = sum(max(value, 0.0) for value in changes.values())
            sells = sum(max(-value, 0.0) for value in changes.values())
            gross_traded = buys + sells
            target_reserve = 1.0 - sum(target.values()) - receivable_weight
            if target_reserve < -1e-12:
                raise BacktestRuntimeError("backtest_target_budget_exceeds_one")
            target_reserve = max(0.0, target_reserve)
            one_way = 0.5 * (gross_traded + abs(target_reserve - pretrade_reserve))
            for security_sid in sorted(all_sids):
                change = changes[security_sid]
                if abs(change) <= 1e-15:
                    continue
                if not _is_tradable(context, security_sid, session, index=context_index):
                    raise BacktestRuntimeError(
                        f"backtest_attempted_to_trade_frozen_security:{security_sid}:{session}"
                    )
                trade_rows.append(
                    {
                        "experiment_run_id": str(experiment_run_id),
                        "decision_session": event_decision_session,
                        "execution_session": session,
                        "security_sid": security_sid,
                        "side": "buy" if change > 0 else "sell",
                        "execution_price": _price(market, security_sid, session, "open_adj"),
                        "pretrade_weight": pretrade_weights.get(security_sid, 0.0),
                        "target_weight": target.get(security_sid, 0.0),
                        "signed_weight_change": change,
                    }
                )
            posttrade_weights = target
            posttrade_reserve = target_reserve
        else:
            posttrade_weights = pretrade_weights
            posttrade_reserve = pretrade_reserve
        close_notionals: dict[str, float] = {}
        for security_sid, weight in posttrade_weights.items():
            if weight <= 0:
                continue
            if can_value_holding(context_index, security_sid, session) and _has_market_price(
                market, security_sid, session
            ):
                close_notionals[security_sid] = (
                    weight
                    * _price(market, security_sid, session, "close_adj")
                    / _price(market, security_sid, session, "open_adj")
                )
            elif _is_removed_member_temporary_market_gap(
                context_index, market, security_sid, session
            ):
                close_notionals[security_sid] = weight
                constraint_reasons.append("removed_member_temporary_missing_market_bar")
            else:
                _require_valuation_hold_evidence(context, security_sid, session, context_index)
                close_notionals[security_sid] = weight
        close_notionals, posttrade_reserve, settled = _apply_lifecycle_settlements(
            context=context,
            market=market,
            session=session,
            close_notionals=close_notionals,
            reserve_notional=posttrade_reserve,
            settlement_currency=settlement_currency,
            context_index=context_index,
        )
        if settled:
            constraint_reasons.append("lifecycle_settlement_applied")
        intraday_factor = sum(close_notionals.values(), posttrade_reserve + receivable_weight)
        if not np.isfinite(intraday_factor) or intraday_factor <= 0:
            raise BacktestRuntimeError("backtest_intraday_factor_is_invalid")
        if pending_distributions:
            pending_distributions = close_entitlements(
                pending_distributions, session=session, overnight_factor=overnight_factor,
                intraday_factor=intraday_factor, price=physical_price,
            )
        gross_nav = prior_gross * overnight_factor * intraday_factor
        cost_fraction = gross_traded * rate
        if not 0 <= cost_fraction < 1:
            raise BacktestRuntimeError("backtest_transaction_cost_is_invalid")
        net_nav = prior_net * overnight_factor * (1.0 - cost_fraction) * intraday_factor
        if min(gross_nav, net_nav) <= 0 or not np.isfinite([gross_nav, net_nav]).all():
            raise BacktestRuntimeError("backtest_nav_is_invalid")
        close_weights = {
            security_sid: notional / intraday_factor
            for security_sid, notional in close_notionals.items()
        }
        reserve_weight = posttrade_reserve / intraday_factor
        pending_cash = tuple(CashReceivable(l.event, l.value / overnight_factor / intraday_factor)
                             for l in pending_cash)
        cash_receivable_weight = sum(l.value for l in pending_cash)
        budget = sum(close_weights.values(), reserve_weight + cash_receivable_weight)
        if not np.isclose(budget, 1.0, rtol=0.0, atol=1e-12):
            raise BacktestRuntimeError("backtest_close_weights_do_not_sum_to_one")
        for security_sid, weight in sorted(close_weights.items()):
            holding_rows.append(
                {
                    "experiment_run_id": str(experiment_run_id),
                    "session_date": session,
                    "security_sid": security_sid,
                    "close_weight": weight,
                }
            )
        if previous_session is not None:
            benchmark_nav *= _price_by_date(benchmark, session, "close_adj") / _price_by_date(
                benchmark, previous_session, "close_adj"
            )
        path_rows.append(
            {
                "experiment_run_id": str(experiment_run_id),
                "strategy_target_id": str(target_id),
                "session_date": session,
                "gross_nav": gross_nav,
                "net_nav": net_nav,
                "benchmark_nav": benchmark_nav,
                "buy_notional_fraction": buys,
                "sell_notional_fraction": sells,
                "gross_traded_fraction": gross_traded,
                "one_way_turnover": one_way,
                "transaction_cost_fraction": cost_fraction,
                "target_risk_weight": target_risk_weight,
                "achieved_risk_weight": sum(posttrade_weights.values()),
                "reserve_weight": reserve_weight,
                "frozen_position_count": sum(
                    not _is_tradable(context, security_sid, session, index=context_index)
                    or _is_removed_member_temporary_market_gap(
                        context_index, market, security_sid, session
                    )
                    for security_sid in posttrade_weights
                ),
                "execution_shortfall_count": shortfall_count,
                "execution_constraint_reason": (
                    None if not constraint_reasons else "|".join(sorted(set(constraint_reasons)))
                ),
                "reserve_rate_staleness_days": reserve_staleness,
                "reserve_rate_quality_status": reserve_quality,
            }
        )
        if receivable_events:
            path_rows[-1]["cash_receivable_weight"] = cash_receivable_weight
            path_rows[-1]["cash_receivable_count"] = len(pending_cash)
            path_rows[-1]["cash_receivable_details"] = [
                dict(security_sid=str(l.event.security_sid), event_id=str(l.event.lifecycle_event_id),
                     weight=l.value, receipt_session=str(l.event.settlement_session)
                     if l.event.settlement_session else None) for l in pending_cash]
        if context_index.unified:
            path_rows[-1]["unknown_status_held_sids"] = "|".join(sorted(unknown_held)) or None
        if timing is not None:
            event = timing_by_close.get(session)
            path_rows[-1].update(
                {
                    "timing_target_fingerprint": timing.fingerprint,
                    "timing_factor_value": None if event is None else event.observation.raw_value,
                    "timing_percentile": None if event is None else event.percentile,
                    "timing_state_before": None if event is None else event.state_before,
                    "timing_state_after": None if event is None else event.state_after,
                    "applied_risk_scalar": (
                        None
                        if latest_timing_decision is None
                        else float(latest_timing_decision.target.risk_scalar)
                    ),
                    "parent_decision_session": (
                        None
                        if latest_timing_decision is None
                        else latest_timing_decision.parent_decision_session
                    ),
                }
            )
        previous_session = session
    path = pd.DataFrame(path_rows)
    trades = pd.DataFrame(trade_rows)
    holdings = pd.DataFrame(
        holding_rows,
        columns=(
            "experiment_run_id",
            "session_date",
            "security_sid",
            "close_weight",
        ),
    )
    _validate_result(
        path,
        expected_id=experiment_run_id,
        expected_strategy_target_id=target_id,
    )
    _validate_holdings(holdings, path=path, expected_id=experiment_run_id)
    return path, trades, holdings


def _strategy_execution_target(
    *,
    context: ResolvedRunContext,
    market: _MarketPriceIndex,
    session: date,
    decision: object,
    pretrade_weights: dict[str, float],
    target_risk_weight: float,
    context_index: _BacktestContextIndex | None = None,
) -> tuple[dict[str, float], int, tuple[str, ...]]:
    from style_rotation.strategy.runtime import (
        StrategyTargetDecision,
        _candidate_execution_slot_shares,
    )

    if not isinstance(decision, StrategyTargetDecision):
        raise TypeError("strategy execution decision has an invalid type")
    frozen = {
        security_sid: weight
        for security_sid, weight in pretrade_weights.items()
        if weight > 0
        and (
            not _can_exit(context, security_sid, session, index=context_index)
            or _is_removed_member_temporary_market_gap(
                context_index or _index_context(context),
                market,
                security_sid,
                session,
            )
        )
    }
    for security_sid in frozen:
        if _is_removed_member_temporary_market_gap(
            context_index or _index_context(context),
            market,
            security_sid,
            session,
        ):
            continue
        _require_trade_restriction_evidence(
            context,
            security_sid,
            session,
            side="sell",
            index=context_index,
        )
    frozen_count = len(frozen)
    remaining_slots = max(0, decision.target_k - frozen_count)
    desired_tradable_risk = max(0.0, target_risk_weight - sum(frozen.values()))

    declared = {str(position.security_sid): position.slot_share for position in decision.positions}
    if (
        not frozen
        and declared
        and np.isclose(
            sum(declared.values()),
            float(decision.target_k),
            rtol=0.0,
            atol=1e-12,
        )
    ):
        # Consume the Strategy target exactly. Execution availability may
        # leave one of these orders pending, but never substitutes a lower rank.
        slot_shares = declared
        shortfall = 0
    else:
        slot_shares, _ignored, shortfall = _candidate_execution_slot_shares(
            decision,
            frozen_sids=set(frozen),
            available=lambda _security_sid: True,
        )
    slot_weight = desired_tradable_risk / remaining_slots if remaining_slots else 0.0
    desired = dict(frozen)
    desired.update(
        {security_sid: share * slot_weight for security_sid, share in slot_shares.items()}
    )
    target: dict[str, float] = {}
    reasons: list[str] = []
    if frozen_count:
        reasons.append("frozen_holding_occupies_strategy_slot")
    if sum(frozen.values()) > target_risk_weight + 1e-12:
        reasons.append("frozen_exposure_exceeds_defense_target")
    candidate_rank = {
        str(candidate.security_sid): candidate.rank for candidate in decision.candidates
    }
    blocked_entries = 0
    blocked_exits = sum(
        (
            security_sid not in declared
            if declared
            else candidate_rank.get(security_sid, decision.target_k + 1) > decision.target_k
        )
        for security_sid in frozen
    )
    for security_sid in sorted(set(pretrade_weights) | set(desired)):
        current_weight = pretrade_weights.get(security_sid, 0.0)
        desired_weight = desired.get(security_sid, 0.0)
        removed_member_market_gap = _is_removed_member_temporary_market_gap(
            context_index or _index_context(context),
            market,
            security_sid,
            session,
        )
        if desired_weight > current_weight + 1e-15 and (
            not _can_enter(context, security_sid, session, index=context_index)
            or removed_member_market_gap
        ):
            if not removed_member_market_gap:
                _require_trade_restriction_evidence(
                    context,
                    security_sid,
                    session,
                    side="buy",
                    index=context_index,
                )
            desired_weight = current_weight
            blocked_entries += 1
        elif desired_weight < current_weight - 1e-15 and (
            not _can_exit(context, security_sid, session, index=context_index)
            or removed_member_market_gap
        ):
            if not removed_member_market_gap:
                _require_trade_restriction_evidence(
                    context,
                    security_sid,
                    session,
                    side="sell",
                    index=context_index,
                )
            desired_weight = current_weight
            blocked_exits += 1
        if desired_weight > 1e-15:
            target[security_sid] = desired_weight
            if not np.isclose(desired_weight, current_weight, rtol=0.0, atol=1e-15):
                # An executable target must have both execution and closing
                # prices. A blocked target may legally have neither.
                _price(market, security_sid, session, "open_adj")
                _price(market, security_sid, session, "close_adj")
    if blocked_entries:
        reasons.append("pending_buy_order")
    if blocked_exits:
        reasons.append("pending_sell_order")
    shortfall += blocked_entries
    if shortfall:
        reasons.append("candidate_exhaustion_left_cash")
    return target, shortfall, tuple(reasons)


def _timing_execution_target(
    *,
    context: ResolvedRunContext,
    market: _MarketPriceIndex,
    session: date,
    decision: TimingTargetDecision,
    pretrade_weights: dict[str, float],
    context_index: _BacktestContextIndex,
) -> tuple[dict[str, float], int, tuple[str, ...]]:
    """Execute exact composed intent with blocked sells taking capital priority.

    Never reselect candidates or redistribute a frozen position's target to another
    ETF. Scale executable BUY increments only when blocked exits leave too little
    cash; preserve the original intent for the next legal open.
    """
    desired = {sid: float(weight) for sid, weight in decision.target.asset_weights}
    if (
        any(not np.isfinite(weight) or weight < 0 for weight in desired.values())
        or sum(desired.values()) > 1 + 1e-12
    ):
        raise BacktestRuntimeError("backtest_timing_target_budget_is_invalid")
    restricted: dict[str, float] = {}
    reasons: list[str] = []
    blocked_buys = blocked_sells = 0
    for sid in sorted(set(pretrade_weights) | set(desired)):
        current = pretrade_weights.get(sid, 0.0)
        wanted = desired.get(sid, 0.0)
        gap = _is_removed_member_temporary_market_gap(context_index, market, sid, session)
        if wanted > current + 1e-15 and (
            gap or not _can_enter(context, sid, session, index=context_index)
        ):
            if not gap:
                _require_trade_restriction_evidence(
                    context,
                    sid,
                    session,
                    side="buy",
                    index=context_index,
                )
            wanted = current
            blocked_buys += 1
        elif wanted < current - 1e-15 and (
            gap or not _can_exit(context, sid, session, index=context_index)
        ):
            if not gap:
                _require_trade_restriction_evidence(
                    context,
                    sid,
                    session,
                    side="sell",
                    index=context_index,
                )
            wanted = current
            blocked_sells += 1
        restricted[sid] = wanted
    retained = {
        sid: min(pretrade_weights.get(sid, 0.0), weight) for sid, weight in restricted.items()
    }
    buys = {
        sid: max(weight - pretrade_weights.get(sid, 0.0), 0.0) for sid, weight in restricted.items()
    }
    budget = max(0.0, 1 - sum(retained.values()))
    wanted_buys = sum(buys.values())
    scale = min(1.0, budget / wanted_buys) if wanted_buys else 1.0
    target = {
        sid: retained[sid] + increase * scale
        for sid, increase in buys.items()
        if retained[sid] + increase * scale > 1e-15
    }
    if blocked_buys:
        reasons.append("pending_buy_order")
    if blocked_sells:
        reasons.append("pending_sell_order")
    if scale < 1 - 1e-12:
        reasons.append("pending_buy_insufficient_cash_after_frozen_exit")
    if sum(target.values()) > sum(desired.values()) + 1e-12:
        reasons.append("frozen_exposure_exceeds_timing_target")
    for sid in set(target) | set(pretrade_weights):
        if abs(target.get(sid, 0.0) - pretrade_weights.get(sid, 0.0)) > 1e-15:
            _price(market, sid, session, "open_adj")
            _price(market, sid, session, "close_adj")
    return target, blocked_buys, tuple(reasons)


def _defense_execution_target(
    *,
    context: ResolvedRunContext,
    market: _MarketPriceIndex,
    session: date,
    pretrade_weights: dict[str, float],
    target_risk_weight: float,
    context_index: _BacktestContextIndex | None = None,
) -> tuple[dict[str, float], tuple[str, ...]]:
    frozen = {
        security_sid: weight
        for security_sid, weight in pretrade_weights.items()
        if weight > 0
        and (
            not _is_tradable(context, security_sid, session, index=context_index)
            or _is_removed_member_temporary_market_gap(
                context_index or _index_context(context),
                market,
                security_sid,
                session,
            )
        )
    }
    for security_sid in frozen:
        if _is_removed_member_temporary_market_gap(
            context_index or _index_context(context),
            market,
            security_sid,
            session,
        ):
            continue
        _require_trade_restriction_evidence(
            context, security_sid, session, side="sell", index=context_index
        )
    tradable = {
        security_sid: weight
        for security_sid, weight in pretrade_weights.items()
        if security_sid not in frozen and weight > 0
    }
    desired = max(0.0, target_risk_weight - sum(frozen.values()))
    current = sum(tradable.values())
    scale = desired / current if current > 0 else 0.0
    target = dict(frozen)
    target.update({security_sid: weight * scale for security_sid, weight in tradable.items()})
    reasons: list[str] = []
    if frozen:
        reasons.append("frozen_holding_preserved_on_defense_event")
    if sum(frozen.values()) > target_risk_weight + 1e-12:
        reasons.append("frozen_exposure_exceeds_defense_target")
    return target, tuple(reasons)


def _index_context(context: ResolvedRunContext) -> _BacktestContextIndex:
    return build_execution_constraint_index(context)


def _is_tradable(
    context: ResolvedRunContext,
    security_sid: str,
    session: date,
    *,
    index: _BacktestContextIndex | None = None,
) -> bool:
    lookup = index or _index_context(context)
    try:
        return is_tradable(lookup, security_sid, session)
    except ExecutionConstraintInvariantError as error:
        raise BacktestRuntimeError(f"backtest_{error}") from error


def _can_enter(
    context: ResolvedRunContext,
    security_sid: str,
    session: date,
    *,
    index: _BacktestContextIndex | None = None,
) -> bool:
    lookup = index or _index_context(context)
    try:
        return can_enter(lookup, security_sid, session)
    except ExecutionConstraintInvariantError as error:
        raise BacktestRuntimeError(f"backtest_{error}") from error


def _can_exit(
    context: ResolvedRunContext,
    security_sid: str,
    session: date,
    *,
    index: _BacktestContextIndex | None = None,
) -> bool:
    lookup = index or _index_context(context)
    try:
        return can_exit(lookup, security_sid, session)
    except ExecutionConstraintInvariantError as error:
        raise BacktestRuntimeError(f"backtest_{error}") from error


def _require_valuation_hold_evidence(context, security_sid, session, index):
    # User-approved missing-input handling: retain the existing holding, make no
    # trade, and preserve the last valuation until quotes/evidence resume. The
    # daily path explicitly identifies every affected security. Never label the
    # missing state as actual market suspension or issue new trading permission.
    if has_unknown_status_evidence(index, security_sid, session):
        return
    _require_frozen_evidence(context, security_sid, session, index=index)


def _require_frozen_evidence(
    context: ResolvedRunContext,
    security_sid: str,
    session: date,
    *,
    index: _BacktestContextIndex | None = None,
) -> None:
    lookup = index or _index_context(context)
    if has_frozen_evidence(lookup, security_sid, session):
        return
    raise BacktestRuntimeError(f"backtest_untradeability_lacks_evidence:{security_sid}:{session}")


def _require_trade_restriction_evidence(
    context: ResolvedRunContext,
    security_sid: str,
    session: date,
    *,
    side: str,
    index: _BacktestContextIndex | None = None,
) -> None:
    lookup = index or _index_context(context)
    if has_trade_restriction_evidence(lookup, security_sid, session, side=side):
        return
    raise BacktestRuntimeError(
        f"backtest_{side}_restriction_lacks_evidence:{security_sid}:{session}"
    )


def _apply_lifecycle_settlements(
    *,
    context: ResolvedRunContext,
    market: _MarketPriceIndex,
    session: date,
    close_notionals: dict[str, float],
    reserve_notional: float,
    settlement_currency: str,
    context_index: _BacktestContextIndex | None = None,
) -> tuple[dict[str, float], float, int]:
    """Apply complete per-share settlement terms at the actual settlement close.

    Ordinary returns remain exclusively on the system total-return coordinate.
    The as-traded close is used only here to translate an already-held source
    Security's value notional into the cash/share terms in lifecycle evidence.
    """

    result = dict(close_notionals)
    settled = 0
    lookup = context_index or _index_context(context)
    events = lookup.settlements_by_session.get(session, ())
    sources = tuple(str(item.security_sid) for item in events)
    if len(sources) != len(set(sources)):
        raise BacktestRuntimeError("backtest_lifecycle_settlement_source_is_duplicated")
    for event in events:
        source_sid = str(event.security_sid)
        source_notional = result.get(source_sid, 0.0)
        if source_notional <= 0:
            continue
        if event.last_trading_session is None or not isinstance(event.settlement_document, dict):
            raise BacktestRuntimeError(
                f"backtest_lifecycle_settlement_evidence_is_incomplete:{source_sid}:{session}"
            )
        legs = event.settlement_document.get("settlement_legs")
        if not isinstance(legs, list) or not legs:
            raise BacktestRuntimeError(
                f"backtest_lifecycle_settlement_legs_are_incomplete:{source_sid}:{session}"
            )
        declared_count = event.settlement_document.get("settlement_leg_count")
        if declared_count is not None and declared_count != len(legs):
            raise BacktestRuntimeError(
                f"backtest_lifecycle_settlement_leg_count_differs:{source_sid}:{session}"
            )
        source_close = _price(
            market,
            source_sid,
            event.last_trading_session,
            "close_as_traded",
        )
        cash_notional = 0.0
        successor_notionals: dict[str, float] = {}
        for leg in legs:
            if not isinstance(leg, dict):
                raise BacktestRuntimeError(
                    f"backtest_lifecycle_settlement_leg_is_invalid:{source_sid}:{session}"
                )
            kind = leg.get("leg_kind")
            if kind == "cash":
                if (
                    leg.get("valuation_policy") != "fixed_cash"
                    or leg.get("currency") != settlement_currency
                    or leg.get("target_security_id") is not None
                    or leg.get("quantity_per_source_share") is not None
                ):
                    raise BacktestRuntimeError(
                        f"backtest_lifecycle_cash_leg_is_invalid:{source_sid}:{session}"
                    )
                amount = _positive_float(
                    leg.get("cash_amount_per_source_share"),
                    error_code="backtest_lifecycle_cash_amount_is_invalid",
                )
                cash_notional += source_notional * amount / source_close
                continue
            if kind == "successor_security":
                target_value = leg.get("target_security_id")
                if (
                    leg.get("valuation_policy") != "successor_market_value"
                    or target_value is None
                    or leg.get("cash_amount_per_source_share") is not None
                ):
                    raise BacktestRuntimeError(
                        f"backtest_lifecycle_successor_leg_is_invalid:{source_sid}:{session}"
                    )
                target_sid = str(target_value)
                quantity = _positive_float(
                    leg.get("quantity_per_source_share"),
                    error_code="backtest_lifecycle_successor_quantity_is_invalid",
                )
                target_close = _price(market, target_sid, session, "close_as_traded")
                successor_notionals[target_sid] = successor_notionals.get(target_sid, 0.0) + (
                    source_notional * quantity * target_close / source_close
                )
                continue
            raise BacktestRuntimeError(
                f"backtest_lifecycle_settlement_leg_kind_is_unknown:{source_sid}:{session}"
            )
        if cash_notional + sum(successor_notionals.values()) <= 0:
            raise BacktestRuntimeError(
                f"backtest_lifecycle_settlement_value_is_invalid:{source_sid}:{session}"
            )
        del result[source_sid]
        reserve_notional += cash_notional
        for target_sid, notional in successor_notionals.items():
            result[target_sid] = result.get(target_sid, 0.0) + notional
        settled += 1
    return result, reserve_notional, settled


def _positive_float(value: object, *, error_code: str) -> float:
    try:
        result = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as error:
        raise BacktestRuntimeError(error_code) from error
    if not np.isfinite(result) or result <= 0:
        raise BacktestRuntimeError(error_code)
    return result


def _reserve_rates(
    frame: pd.DataFrame,
    *,
    series_key: str,
) -> tuple[AvailableRate, ...]:
    required = {"series_key", "observation_date", "available_date", "annual_rate_percent"}
    if not required.issubset(frame.columns):
        raise BacktestRuntimeError("backtest_reserve_rate_schema_is_incomplete")
    local = frame.loc[frame["series_key"].astype(str).eq(series_key)].copy()
    local = local.loc[pd.to_numeric(local["annual_rate_percent"], errors="coerce").notna()]
    if local.empty or local.duplicated(["observation_date"]).any():
        raise BacktestRuntimeError("backtest_reserve_rate_rows_are_empty_or_duplicated")
    return tuple(
        AvailableRate(
            observation_date=pd.Timestamp(row["observation_date"]).date(),
            available_date=pd.Timestamp(row["available_date"]).date(),
            annual_rate_percent=Decimal(str(row["annual_rate_percent"])),
        )
        for _, row in local.sort_values("observation_date", kind="mergesort").iterrows()
    )


def _reserve_factors(
    rates: tuple[AvailableRate, ...] | None,
    *,
    sessions: tuple[date, ...],
) -> dict[date, tuple[float, int | None, str]]:
    if rates is None:
        return {}
    result = calculate_reserve_intervals(rates, sessions, warning_after_days=5, error_after_days=10)
    if result.has_errors:
        first = next(item for item in result.issues if item.severity == "error")
        raise BacktestRuntimeError(f"backtest_reserve_rate_gate_failed:{first.rule_code}")
    return {
        item.interval_end: (
            float(item.accrual_factor),
            item.staleness_days,
            item.quality_status,
        )
        for item in result.intervals
    }


def _price(
    panel: _MarketPriceIndex,
    security_sid: str,
    session: date,
    field: str,
) -> float:
    series = panel.by_security.get(security_sid)
    if series is None:
        raise BacktestRuntimeError(
            f"backtest_held_or_traded_security_is_unpriced:{security_sid}:{session}"
        )
    values = _price_values(series, field)
    session_day = _session_day(session)
    index = int(np.searchsorted(series.session_days, session_day))
    if index >= len(series.session_days) or int(series.session_days[index]) != session_day:
        raise BacktestRuntimeError(
            f"backtest_held_or_traded_security_is_unpriced:{security_sid}:{session}"
        )
    return float(values[index])


def _price_on_or_before(
    panel: _MarketPriceIndex,
    security_sid: str,
    session: date,
    field: str,
) -> float:
    """Resolve a held position's last legal valuation through a frozen gap."""

    series = panel.by_security.get(security_sid)
    if series is None:
        raise BacktestRuntimeError(
            f"backtest_held_or_traded_security_is_unpriced:{security_sid}:{session}"
        )
    values = _price_values(series, field)
    index = int(np.searchsorted(series.session_days, _session_day(session), side="right")) - 1
    if index < 0:
        raise BacktestRuntimeError(
            f"backtest_held_or_traded_security_is_unpriced:{security_sid}:{session}"
        )
    return float(values[index])


def _has_market_price(
    panel: _MarketPriceIndex,
    security_sid: str,
    session: date,
) -> bool:
    series = panel.by_security.get(security_sid)
    if series is None:
        return False
    session_day = _session_day(session)
    index = int(np.searchsorted(series.session_days, session_day))
    return index < len(series.session_days) and int(series.session_days[index]) == session_day


def _is_removed_member_temporary_market_gap(
    context_index: _BacktestContextIndex,
    market: _MarketPriceIndex,
    security_sid: str,
    session: date,
) -> bool:
    """Recognize a temporary execution gap after membership eligibility ended.

    Asset-state intervals intentionally end with selectable membership, while
    the execution view retains later prices so an existing holding can exit.
    Freeze such a holding only when prices exist on both sides of the missing
    session. Current-member and terminal price loss remain fail-closed.
    """

    series = market.by_security.get(security_sid)
    if series is None:
        return False
    session_day = _session_day(session)
    position = int(np.searchsorted(series.session_days, session_day))
    if position < len(series.session_days) and int(series.session_days[position]) == session_day:
        return False
    if position <= 0 or position >= len(series.session_days):
        return False
    states = context_index.asset_states_by_security.get(security_sid, ())
    active = tuple(
        item
        for item in states
        if (item.effective_from is None or item.effective_from <= session)
        and (item.effective_to is None or session < item.effective_to)
    )
    if active:
        return False
    return any(
        item.is_member and item.effective_to is not None and item.effective_to <= session
        for item in states
    )


def _price_by_date(panel: _SecurityPriceSeries, session: date, field: str) -> float:
    values = _price_values(panel, field)
    session_day = _session_day(session)
    index = int(np.searchsorted(panel.session_days, session_day))
    if index >= len(panel.session_days) or int(panel.session_days[index]) != session_day:
        raise BacktestRuntimeError(f"backtest_benchmark_is_unpriced:{session}")
    return float(values[index])


def _price_values(panel: _SecurityPriceSeries, field: str) -> np.ndarray:
    if field == "open_adj":
        return panel.open_adj
    if field == "close_adj":
        return panel.close_adj
    if field == "open_as_traded" and panel.open_as_traded is not None:
        return panel.open_as_traded
    if field == "close_as_traded" and panel.close_as_traded is not None:
        return panel.close_as_traded
    raise BacktestRuntimeError("backtest_held_or_traded_security_price_is_invalid")


def _session_day(session: date) -> int:
    return (session - _EPOCH_DAY).days


def _validate_result(
    path: pd.DataFrame,
    *,
    expected_id: uuid.UUID,
    expected_strategy_target_id: uuid.UUID,
) -> None:
    if path.empty or path.duplicated(["experiment_run_id", "session_date"]).any():
        raise BacktestRuntimeError("backtest_result_primary_key_is_empty_or_duplicated")
    if set(path["experiment_run_id"]) != {str(expected_id)}:
        raise BacktestRuntimeError("backtest_result_identity_differs_from_rows")
    if set(path["strategy_target_id"]) != {str(expected_strategy_target_id)}:
        raise BacktestRuntimeError("backtest_strategy_target_identity_differs_from_rows")
    initial = path.iloc[0]
    if not all(
        float(initial[column]) == 1.0 for column in ("gross_nav", "net_nav", "benchmark_nav")
    ):
        raise BacktestRuntimeError("backtest_result_does_not_start_at_wealth_one")
    if not all(
        float(initial[column]) == 0.0
        for column in (
            "buy_notional_fraction",
            "sell_notional_fraction",
            "gross_traded_fraction",
            "transaction_cost_fraction",
        )
    ):
        raise BacktestRuntimeError("backtest_baseline_row_contains_execution")
    numeric = path[
        [
            "gross_nav",
            "net_nav",
            "benchmark_nav",
            "buy_notional_fraction",
            "sell_notional_fraction",
            "gross_traded_fraction",
            "one_way_turnover",
            "transaction_cost_fraction",
            "target_risk_weight",
            "achieved_risk_weight",
            "reserve_weight",
            "frozen_position_count",
            "execution_shortfall_count",
        ]
    ].to_numpy(dtype=np.float64)
    if not np.isfinite(numeric).all() or bool((numeric[:, :3] <= 0).any()):
        raise BacktestRuntimeError("backtest_result_contains_invalid_values")
    if not np.allclose(
        path["gross_traded_fraction"],
        path["buy_notional_fraction"] + path["sell_notional_fraction"],
        rtol=0.0,
        atol=1e-12,
    ):
        raise BacktestRuntimeError("backtest_gross_traded_fraction_does_not_reconcile")


def _validate_holdings(
    holdings: pd.DataFrame,
    *,
    path: pd.DataFrame,
    expected_id: uuid.UUID,
) -> None:
    required = {
        "experiment_run_id",
        "session_date",
        "security_sid",
        "close_weight",
    }
    if set(holdings.columns) != required:
        raise BacktestRuntimeError("backtest_holdings_schema_is_invalid")
    if holdings.duplicated(["session_date", "security_sid"]).any():
        raise BacktestRuntimeError("backtest_holdings_primary_key_is_duplicated")
    if not holdings.empty:
        if set(holdings["experiment_run_id"]) != {str(expected_id)}:
            raise BacktestRuntimeError("backtest_holdings_identity_differs_from_rows")
        weights = holdings["close_weight"].to_numpy(dtype=np.float64)
        if not np.isfinite(weights).all() or bool((weights <= 0).any()):
            raise BacktestRuntimeError("backtest_holdings_contain_invalid_weights")
    observed = holdings.groupby("session_date")["close_weight"].sum()
    observed_by_session = path["session_date"].map(observed).fillna(0.0)
    expected_risk_weight = 1.0 - path["reserve_weight"].to_numpy(dtype=np.float64)
    if "cash_receivable_weight" in path:
        pending = path.cash_receivable_weight.to_numpy(dtype=np.float64)
        if not np.isfinite(pending).all() or (pending < 0).any():
            raise BacktestRuntimeError("backtest_receivable_weight_invalid")
        expected_risk_weight -= pending
    if not np.allclose(
        observed_by_session.to_numpy(dtype=np.float64),
        expected_risk_weight,
        rtol=0.0,
        atol=1e-12,
    ):
        raise BacktestRuntimeError("backtest_holdings_do_not_reconcile_with_reserve")


__all__ = [
    "BacktestExecutionStats",
    "BacktestRunRequest",
    "BacktestRuntime",
    "BacktestRuntimeError",
    "BacktestRuntimeResult",
]


@dataclass(frozen=True)
class InvestmentBacktestResult:
    target_plan: InvestmentTargetPlan
    request: BacktestRunRequest
    daily_path: pd.DataFrame
    trades: pd.DataFrame
    holdings: pd.DataFrame

    @property
    def result_fingerprint(self) -> str:
        return sha256_hexdigest(
            {
                "schema": "migratory_bird.investment_backtest.v0.25",
                "target_plan": self.target_plan.fingerprint,
                "cost_profile": self.request.cost_profile_key,
                "execution_policy": "exact_target_pending_retry_v1",
            }
        )

    @property
    def result_id(self) -> uuid.UUID:
        return uuid.uuid5(uuid.NAMESPACE_URL, self.result_fingerprint)


def run_investment_target_plan(
    inputs: ResolvedRunInputs,
    plan: InvestmentTargetPlan,
    request: BacktestRunRequest,
    *,
    check_cancelled: Callable[[], None] | None = None,
) -> InvestmentBacktestResult:
    """Use the same execution loop for independent timing and composed strategies."""
    context = inputs.context
    if plan.run_context_id != context.run_context_id:
        raise BacktestRuntimeError("investment_target_context_mismatch")
    calendar = common_execution_sessions(inputs)
    next_sessions = dict(zip(calendar[:-1], calendar[1:], strict=True))
    allowed = {str(sid) for sid in context.available_security_sids}
    previous = None
    for decision in plan.decisions:
        if previous is not None and decision.decision_session <= previous:
            raise BacktestRuntimeError("investment_target_dates_not_unique_sorted")
        previous = decision.decision_session
        if next_sessions.get(decision.decision_session) != decision.execution_session:
            raise BacktestRuntimeError("investment_target_execution_not_next_session")
        if (
            not context.window.requested_start
            < decision.execution_session
            <= context.window.result_end_session
        ):
            raise BacktestRuntimeError("investment_target_outside_evaluation_window")
        if decision.parent_decision_session > decision.decision_session:
            raise BacktestRuntimeError("investment_target_parent_in_future")
        scalar = decision.target.risk_scalar
        if not scalar.is_finite() or not 0 <= scalar <= 1:
            raise BacktestRuntimeError("investment_target_scalar_invalid")
        weights = decision.target.asset_weights
        if (
            len({sid for sid, _ in weights}) != len(weights)
            or not {sid for sid, _ in weights} <= allowed
        ):
            raise BacktestRuntimeError("investment_target_subjects_invalid")
        if any(not w.is_finite() or w < 0 for _, w in weights):
            raise BacktestRuntimeError("investment_target_weights_invalid")
        total = sum((w for _, w in weights), Decimal(0))
        cash = decision.target.cash_weight
        if not cash.is_finite() or cash < 0 or abs(total + cash - 1) > Decimal("1e-12"):
            raise BacktestRuntimeError("investment_target_budget_invalid")
    # Resolve from investment identity, never from the signal source or a
    # caller-supplied environment name alone.
    environment = require_market_execution_environment(
        context.market_execution_environment_key,
        AssetRuntimeScope(
            universe_key=context.universe_key,
            market_keys=context.market_keys,
            instrument_families=context.instrument_families,
            currencies=context.currencies,
            calendar_keys=context.calendar_keys,
        ),
    )
    if request.cost_profile_key not in environment.cost_profile_keys:
        raise BacktestRuntimeError("backtest_cost_profile_not_supported_by_environment")
    path, trades, holdings = _simulate(
        context=context,
        strategy=None,
        sessions=_result_sessions(inputs._frame_view("calendar"), context=context, strategy=None),
        market=_market_panel(inputs._execution_market_view()),
        benchmark=_benchmark_panel(inputs._frame_view(environment.benchmark_dataset_role)),
        cost_bps=_cost_basis_points(request.cost_profile_key),
        experiment_run_id=request.experiment_run_id,
        defense=None,
        reserve_rates=None,
        settlement_currency=context.currencies[0],
        target_plan=plan,
        check_cancelled=check_cancelled,
    )
    return InvestmentBacktestResult(plan, request, path, trades, holdings)
