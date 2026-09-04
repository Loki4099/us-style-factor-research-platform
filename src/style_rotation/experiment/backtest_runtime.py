"""Daily self-financing v0.24 backtest over exact Strategy targets."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

import numpy as np
import pandas as pd

from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.reserve import AvailableRate, calculate_reserve_intervals
from style_rotation.experiment.run_context import (
    ResolvedRunContext,
    ResolvedRunInputs,
    RunLifecycleEvent,
    RunSecurityEligibility,
)
from style_rotation.strategy.defense import RelativeStrengthDefenseResult
from style_rotation.strategy.runtime import StrategyRuntimeResult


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


@dataclass(frozen=True, slots=True)
class BacktestRuntimeResult:
    result_id: uuid.UUID
    result_fingerprint: str
    request: BacktestRunRequest
    strategy: StrategyRuntimeResult
    daily_path: pd.DataFrame
    trades: pd.DataFrame
    stats: BacktestExecutionStats
    reused: bool = False


@dataclass(frozen=True, slots=True)
class _BacktestContextIndex:
    """Process-local lookup index for the immutable run context.

    Eligibility and lifecycle evidence are interval records.  Scanning their
    full tuples for every held security on every session makes a long-history
    backtest quadratic in practice, even though the evidence never changes
    during a run.
    """

    eligibility_by_security: dict[str, tuple[RunSecurityEligibility, ...]]
    lifecycle_by_security: dict[str, tuple[RunLifecycleEvent, ...]]
    settlements_by_session: dict[date, tuple[RunLifecycleEvent, ...]]


class BacktestRuntime:
    """Simulate held assets only; an unheld universe member needs no daily bar."""

    def __init__(self) -> None:
        self._cache: dict[str, BacktestRuntimeResult] = {}
        self._market_panels: dict[str, pd.DataFrame] = {}
        self._benchmark_panels: dict[str, pd.DataFrame] = {}
        self._gross_simulations: dict[str, tuple[pd.DataFrame, pd.DataFrame]] = {}

    def run(
        self,
        inputs: ResolvedRunInputs,
        strategy: StrategyRuntimeResult,
        request: BacktestRunRequest,
        defense: RelativeStrengthDefenseResult | None = None,
    ) -> BacktestRuntimeResult:
        context = inputs.context
        if not context.factor_dataset_ids or strategy.run_context_id != context.run_context_id:
            raise BacktestRuntimeError("backtest_run_context_differs_from_strategy")
        if request.experiment_run_id != strategy.request.experiment_run_id:
            raise BacktestRuntimeError("backtest_experiment_identity_differs_from_strategy")
        if (defense is None) != (strategy.request.defense_variant_key == "none"):
            raise BacktestRuntimeError("backtest_defense_binding_differs_from_strategy")
        if (
            defense is not None
            and defense.defense_variant_key != strategy.request.defense_variant_key
        ):
            raise BacktestRuntimeError("backtest_defense_identity_differs_from_strategy")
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
            "benchmark_data_binding_id": context.binding("benchmark_market").dataset_revision_id,
            "cost_profile_key": request.cost_profile_key,
            "reserve_rate_data_binding_id": (
                None
                if defense is None
                else context.binding("treasury_3mo").dataset_revision_id
            ),
            "lifecycle_evidence_fingerprints": tuple(
                item.evidence_fingerprint for item in context.lifecycle_events
            ),
            "strategy_target_dataset_id": strategy.target_dataset_id,
            "experiment_run_id": request.experiment_run_id,
        }
        fingerprint = sha256_hexdigest(identity)
        cached = self._cache.get(fingerprint)
        if cached is not None:
            return replace(
                cached,
                reused=True,
                daily_path=cached.daily_path.copy(deep=True),
                trades=cached.trades.copy(deep=True),
            )
        sessions = _result_sessions(
            inputs._frame_view("calendar"), context=context, strategy=strategy
        )
        panel_key = sha256_hexdigest(
            {
                "run_context_id": context.run_context_id,
                "valuation_revision_id": context.binding(
                    "valuation_market"
                ).dataset_revision_id,
                "benchmark_revision_id": context.binding(
                    "benchmark_market"
                ).dataset_revision_id,
                "resolved_window": context.window.identity_document(),
            }
        )
        market = self._market_panels.get(panel_key)
        benchmark = self._benchmark_panels.get(panel_key)
        panel_reused = market is not None and benchmark is not None
        if market is None or benchmark is None:
            market = _market_panel(inputs._execution_market_view())
            benchmark = _benchmark_panel(
                inputs._frame_view("benchmark_market"), context=context
            )
            self._market_panels[panel_key] = market
            self._benchmark_panels[panel_key] = benchmark
        result_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"migratorybird:v0.24:backtest-result:{fingerprint}",
        )
        gross_key = sha256_hexdigest(
            {
                "schema": "migratory_bird.cost_neutral_backtest_trace.v0.24",
                "run_context_id": context.run_context_id,
                "strategy_id": strategy.strategy_id,
                "source_score_fingerprint": strategy.source_score_fingerprint,
                "schedule_fingerprint": strategy.schedule.schedule_fingerprint,
                "decisions": strategy.decisions,
                "defense_result_fingerprint": (
                    None if defense is None else defense.result_fingerprint
                ),
                "result_sessions": sessions,
            }
        )
        cached_gross = self._gross_simulations.get(gross_key)
        gross_path_reused = cached_gross is not None
        if cached_gross is None:
            base_path, base_trades = _simulate(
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
                    if defense is None
                    else _reserve_rates(inputs._frame_view("treasury_3mo"))
                ),
            )
            self._gross_simulations[gross_key] = (
                base_path.copy(deep=True),
                base_trades.copy(deep=True),
            )
        else:
            base_path, base_trades = cached_gross
            base_path = base_path.copy(deep=True)
            base_trades = base_trades.copy(deep=True)
        base_path["experiment_run_id"] = str(request.experiment_run_id)
        if not base_trades.empty:
            base_trades["experiment_run_id"] = str(request.experiment_run_id)
        daily_path = _apply_cost_profile(
            base_path,
            cost_bps=cost_bps,
            experiment_run_id=request.experiment_run_id,
        )
        trades = base_trades
        result = BacktestRuntimeResult(
            result_id=result_id,
            result_fingerprint=fingerprint,
            request=request,
            strategy=strategy,
            daily_path=daily_path,
            trades=trades,
            stats=BacktestExecutionStats(
                session_count=len(daily_path),
                decision_count=len(strategy.decisions),
                trade_count=len(trades),
                unique_traded_security_count=trades["security_sid"].nunique()
                if not trades.empty
                else 0,
                input_panel_reused=panel_reused,
                gross_path_reused=gross_path_reused,
            ),
        )
        self._cache[fingerprint] = result
        return replace(
            result,
            daily_path=result.daily_path.copy(deep=True),
            trades=result.trades.copy(deep=True),
        )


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
) -> pd.DataFrame:
    result = gross_path.copy(deep=True)
    cost = result["gross_traded_fraction"].to_numpy(dtype=np.float64) * (
        cost_bps / 10_000.0
    )
    if not np.isfinite(cost).all() or bool((cost < 0).any()) or bool((cost >= 1).any()):
        raise BacktestRuntimeError("backtest_transaction_cost_is_invalid")
    result["transaction_cost_fraction"] = cost
    result["net_nav"] = result["gross_nav"].to_numpy(dtype=np.float64) * np.cumprod(
        1.0 - cost
    )
    _validate_result(result, expected_id=experiment_run_id)
    return result


def _result_sessions(
    calendar: pd.DataFrame,
    *,
    context: ResolvedRunContext,
    strategy: StrategyRuntimeResult,
) -> tuple[date, ...]:
    required = {"calendar_key", "session_date"}
    if not required.issubset(calendar.columns):
        raise BacktestRuntimeError("backtest_calendar_schema_is_incomplete")
    frame = calendar.loc[calendar["calendar_key"].astype(str).isin(context.calendar_keys)].copy()
    frame["session_date"] = pd.to_datetime(frame["session_date"], errors="raise").dt.date
    if frame.duplicated(["calendar_key", "session_date"]).any():
        raise BacktestRuntimeError("backtest_calendar_primary_key_is_duplicated")
    counts = frame.groupby("session_date", sort=True)["calendar_key"].nunique()
    common = tuple(
        session
        for session, count in counts.items()
        if count == len(context.calendar_keys)
        and strategy.decisions[0].execution_session
        <= session
        <= context.window.result_end_session
    )
    if not common or common[-1] != context.window.result_end_session:
        raise BacktestRuntimeError("backtest_result_window_is_not_covered_by_calendar")
    return common


def _market_panel(frame: pd.DataFrame) -> pd.DataFrame:
    required = {"security_sid", "session_date", "open_adj", "close_adj"}
    if not required.issubset(frame.columns):
        raise BacktestRuntimeError("backtest_market_schema_is_incomplete")
    optional = {"close_as_traded"} & set(frame.columns)
    panel = frame.loc[:, sorted(required | optional)].copy()
    panel["security_sid"] = panel["security_sid"].astype(str)
    panel["session_date"] = pd.to_datetime(
        panel["session_date"], errors="raise"
    ).dt.normalize()
    panel["open_adj"] = pd.to_numeric(panel["open_adj"], errors="raise").astype(float)
    panel["close_adj"] = pd.to_numeric(panel["close_adj"], errors="raise").astype(float)
    if "close_as_traded" in panel:
        panel["close_as_traded"] = pd.to_numeric(
            panel["close_as_traded"], errors="raise"
        ).astype(float)
    if panel.duplicated(["security_sid", "session_date"]).any():
        raise BacktestRuntimeError("backtest_market_security_session_is_duplicated")
    numeric_fields = ["open_adj", "close_adj"]
    if "close_as_traded" in panel:
        numeric_fields.append("close_as_traded")
    numeric = panel[numeric_fields].to_numpy(dtype=np.float64)
    if not np.isfinite(numeric).all() or bool((numeric <= 0).any()):
        raise BacktestRuntimeError("backtest_market_price_is_invalid")
    return panel.set_index(["security_sid", "session_date"]).sort_index()


def _benchmark_panel(frame: pd.DataFrame, *, context: ResolvedRunContext) -> pd.DataFrame:
    panel = _market_panel(frame).reset_index()
    candidates = {
        str(item.security_sid)
        for item in context.security_eligibility
        if item.security_key.lower() in {"spy", "v024:spy"}
    }
    available = set(panel["security_sid"])
    matches = candidates & available
    if len(matches) == 1:
        selected = matches.pop()
    elif panel["security_sid"].nunique() == 1:
        selected = str(panel["security_sid"].iloc[0])
    else:
        raise BacktestRuntimeError("backtest_spy_benchmark_cannot_be_resolved_exactly_once")
    return panel.loc[panel["security_sid"].eq(selected)].set_index("session_date").sort_index()


def _simulate(
    *,
    context: ResolvedRunContext,
    strategy: StrategyRuntimeResult,
    sessions: tuple[date, ...],
    market: pd.DataFrame,
    benchmark: pd.DataFrame,
    cost_bps: float,
    experiment_run_id: uuid.UUID,
    defense: RelativeStrengthDefenseResult | None,
    reserve_rates: tuple[AvailableRate, ...] | None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    context_index = _index_context(context)
    decision_by_execution = {item.execution_session: item for item in strategy.decisions}
    defense_by_execution = (
        {}
        if defense is None
        else {item.execution_date: item for item in defense.decisions}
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
    rate = cost_bps / 10_000.0
    target_risk_weight = 1.0
    if defense is not None:
        prior_defense = tuple(
            item for item in defense.decisions if item.execution_date <= sessions[0]
        )
        if prior_defense:
            target_risk_weight = float(prior_defense[-1].target_risk_budget)
    for session in sessions:
        prior_gross = gross_nav
        prior_net = net_nav
        if previous_session is None:
            open_notionals: dict[str, float] = {}
            reserve_open = reserve_weight
        else:
            open_notionals = {}
            for security_sid, weight in close_weights.items():
                if weight <= 0:
                    continue
                if _is_tradable(context, security_sid, session, index=context_index):
                    open_notionals[security_sid] = (
                        weight
                        * _price(market, security_sid, session, "open_adj")
                        / _price(market, security_sid, previous_session, "close_adj")
                    )
                else:
                    _require_frozen_evidence(
                        context, security_sid, session, index=context_index
                    )
                    open_notionals[security_sid] = weight
            reserve_factor, reserve_staleness, reserve_quality = reserve_by_end.get(
                session,
                (1.0, None, "not_bound"),
            )
            reserve_open = reserve_weight * reserve_factor
        if previous_session is None:
            reserve_staleness = None
            reserve_quality = "not_applicable"
        overnight_factor = sum(open_notionals.values(), reserve_open)
        if not np.isfinite(overnight_factor) or overnight_factor <= 0:
            raise BacktestRuntimeError("backtest_overnight_factor_is_invalid")
        pretrade_weights = {
            security_sid: notional / overnight_factor
            for security_sid, notional in open_notionals.items()
        }
        pretrade_reserve = reserve_open / overnight_factor
        strategy_decision = decision_by_execution.get(session)
        defense_decision = defense_by_execution.get(session)
        if defense_decision is not None:
            target_risk_weight = float(defense_decision.target_risk_budget)
        buys = sells = gross_traded = one_way = 0.0
        shortfall_count = 0
        constraint_reasons: list[str] = []
        event_decision_session: date | None = None
        if strategy_decision is not None:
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
        elif defense_decision is not None:
            target, reasons = _defense_execution_target(
                context=context,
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
            all_sids = set(pretrade_weights) | set(target)
            changes = {
                security_sid: target.get(security_sid, 0.0)
                - pretrade_weights.get(security_sid, 0.0)
                for security_sid in all_sids
            }
            buys = sum(max(value, 0.0) for value in changes.values())
            sells = sum(max(-value, 0.0) for value in changes.values())
            gross_traded = buys + sells
            target_reserve = 1.0 - sum(target.values())
            if target_reserve < -1e-12:
                raise BacktestRuntimeError("backtest_target_budget_exceeds_one")
            target_reserve = max(0.0, target_reserve)
            one_way = 0.5 * (gross_traded + abs(target_reserve - pretrade_reserve))
            for security_sid in sorted(all_sids):
                change = changes[security_sid]
                if abs(change) <= 1e-15:
                    continue
                if not _is_tradable(
                    context, security_sid, session, index=context_index
                ):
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
        close_notionals = {
            security_sid: (
                weight
                if not _is_tradable(
                    context, security_sid, session, index=context_index
                )
                else weight
                * _price(market, security_sid, session, "close_adj")
                / _price(market, security_sid, session, "open_adj")
            )
            for security_sid, weight in posttrade_weights.items()
            if weight > 0
        }
        close_notionals, posttrade_reserve, settled = _apply_lifecycle_settlements(
            context=context,
            market=market,
            session=session,
            close_notionals=close_notionals,
            reserve_notional=posttrade_reserve,
            context_index=context_index,
        )
        if settled:
            constraint_reasons.append("lifecycle_settlement_applied")
        intraday_factor = sum(close_notionals.values(), posttrade_reserve)
        if not np.isfinite(intraday_factor) or intraday_factor <= 0:
            raise BacktestRuntimeError("backtest_intraday_factor_is_invalid")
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
        budget = sum(close_weights.values(), reserve_weight)
        if not np.isclose(budget, 1.0, rtol=0.0, atol=1e-12):
            raise BacktestRuntimeError("backtest_close_weights_do_not_sum_to_one")
        if previous_session is None:
            benchmark_nav = _price_by_date(benchmark, session, "close_adj") / _price_by_date(
                benchmark, session, "open_adj"
            )
        else:
            benchmark_nav *= _price_by_date(
                benchmark, session, "close_adj"
            ) / _price_by_date(benchmark, previous_session, "close_adj")
        path_rows.append(
            {
                "experiment_run_id": str(experiment_run_id),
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
                "reserve_weight": posttrade_reserve,
                "frozen_position_count": sum(
                    not _is_tradable(
                        context, security_sid, session, index=context_index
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
        previous_session = session
    path = pd.DataFrame(path_rows)
    trades = pd.DataFrame(trade_rows)
    _validate_result(path, expected_id=experiment_run_id)
    return path, trades


def _strategy_execution_target(
    *,
    context: ResolvedRunContext,
    market: pd.DataFrame,
    session: date,
    decision: object,
    pretrade_weights: dict[str, float],
    target_risk_weight: float,
    context_index: _BacktestContextIndex | None = None,
) -> tuple[dict[str, float], int, tuple[str, ...]]:
    from style_rotation.strategy.runtime import StrategyTargetDecision

    if not isinstance(decision, StrategyTargetDecision):
        raise TypeError("strategy execution decision has an invalid type")
    frozen = {
        security_sid: weight
        for security_sid, weight in pretrade_weights.items()
        if weight > 0
        and not _is_tradable(context, security_sid, session, index=context_index)
    }
    for security_sid in frozen:
        _require_frozen_evidence(context, security_sid, session, index=context_index)
    frozen_count = len(frozen)
    remaining_slots = max(0, decision.target_k - frozen_count)
    desired_tradable_risk = max(0.0, target_risk_weight - sum(frozen.values()))
    per_slot = desired_tradable_risk / remaining_slots if remaining_slots else 0.0
    selected: list[str] = []
    skipped = 0
    for candidate in (() if remaining_slots == 0 else decision.candidates):
        security_sid = str(candidate.security_sid)
        if security_sid in frozen:
            continue
        if not _is_tradable(context, security_sid, session, index=context_index):
            _require_frozen_evidence(context, security_sid, session, index=context_index)
            skipped += 1
            continue
        try:
            _price(market, security_sid, session, "open_adj")
            _price(market, security_sid, session, "close_adj")
        except BacktestRuntimeError:
            # A selectable/tradable candidate with no execution price is an
            # upstream data-quality defect, never a reason to skip silently.
            raise
        selected.append(security_sid)
        if len(selected) == remaining_slots:
            break
    target = dict(frozen)
    target.update({security_sid: per_slot for security_sid in selected})
    shortfall = max(0, remaining_slots - len(selected))
    reasons: list[str] = []
    if frozen_count:
        reasons.append("frozen_holding_occupies_strategy_slot")
    if sum(frozen.values()) > target_risk_weight + 1e-12:
        reasons.append("frozen_exposure_exceeds_defense_target")
    if skipped:
        reasons.append("untradeable_new_candidate_skipped")
    if shortfall:
        reasons.append("candidate_exhaustion_left_cash")
    return target, shortfall, tuple(reasons)


def _defense_execution_target(
    *,
    context: ResolvedRunContext,
    session: date,
    pretrade_weights: dict[str, float],
    target_risk_weight: float,
    context_index: _BacktestContextIndex | None = None,
) -> tuple[dict[str, float], tuple[str, ...]]:
    frozen = {
        security_sid: weight
        for security_sid, weight in pretrade_weights.items()
        if weight > 0
        and not _is_tradable(context, security_sid, session, index=context_index)
    }
    for security_sid in frozen:
        _require_frozen_evidence(context, security_sid, session, index=context_index)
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
    eligibility: dict[str, list[RunSecurityEligibility]] = {}
    lifecycle: dict[str, list[RunLifecycleEvent]] = {}
    settlements: dict[date, list[RunLifecycleEvent]] = {}
    for eligibility_item in context.security_eligibility:
        eligibility.setdefault(str(eligibility_item.security_sid), []).append(
            eligibility_item
        )
    for lifecycle_item in context.lifecycle_events:
        lifecycle.setdefault(str(lifecycle_item.security_sid), []).append(lifecycle_item)
        if lifecycle_item.settlement_session is not None:
            settlements.setdefault(lifecycle_item.settlement_session, []).append(
                lifecycle_item
            )
    return _BacktestContextIndex(
        eligibility_by_security={key: tuple(value) for key, value in eligibility.items()},
        lifecycle_by_security={key: tuple(value) for key, value in lifecycle.items()},
        settlements_by_session={key: tuple(value) for key, value in settlements.items()},
    )


def _is_tradable(
    context: ResolvedRunContext,
    security_sid: str,
    session: date,
    *,
    index: _BacktestContextIndex | None = None,
) -> bool:
    lookup = index or _index_context(context)
    terminal = tuple(
        item
        for item in lookup.lifecycle_by_security.get(security_sid, ())
        if item.last_trading_session is not None
        and session > item.last_trading_session
    )
    if terminal:
        return False
    matches = tuple(
        item
        for item in lookup.eligibility_by_security.get(security_sid, ())
        if (item.effective_from is None or item.effective_from <= session)
        and (item.effective_to is None or session < item.effective_to)
    )
    if len(matches) > 1:
        raise BacktestRuntimeError("backtest_trading_state_intervals_overlap")
    if matches:
        return matches[0].is_tradable
    return True


def _require_frozen_evidence(
    context: ResolvedRunContext,
    security_sid: str,
    session: date,
    *,
    index: _BacktestContextIndex | None = None,
) -> None:
    lookup = index or _index_context(context)
    states = tuple(
        item
        for item in lookup.eligibility_by_security.get(security_sid, ())
        if (item.effective_from is None or item.effective_from <= session)
        and (item.effective_to is None or session < item.effective_to)
        and not item.is_tradable
    )
    lifecycle = tuple(
        item
        for item in lookup.lifecycle_by_security.get(security_sid, ())
        if item.last_trading_session is not None
        and session > item.last_trading_session
        and item.settlement_session is not None
        and session <= item.settlement_session
    )
    if states:
        state = states[0]
        if state.reason_codes and state.valuation_state:
            return
    if lifecycle:
        return
    raise BacktestRuntimeError(
        f"backtest_untradeability_lacks_evidence:{security_sid}:{session}"
    )


def _apply_lifecycle_settlements(
    *,
    context: ResolvedRunContext,
    market: pd.DataFrame,
    session: date,
    close_notionals: dict[str, float],
    reserve_notional: float,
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
                    or leg.get("currency") != "USD"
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


def _reserve_rates(frame: pd.DataFrame) -> tuple[AvailableRate, ...]:
    required = {"series_key", "observation_date", "available_date", "annual_rate_percent"}
    if not required.issubset(frame.columns):
        raise BacktestRuntimeError("backtest_reserve_rate_schema_is_incomplete")
    local = frame.loc[frame["series_key"].astype(str).eq("dgs3mo_daily")].copy()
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


def _price(panel: pd.DataFrame, security_sid: str, session: date, field: str) -> float:
    try:
        value = float(panel.at[(security_sid, pd.Timestamp(session)), field])
    except KeyError as error:
        raise BacktestRuntimeError(
            f"backtest_held_or_traded_security_is_unpriced:{security_sid}:{session}"
        ) from error
    if not np.isfinite(value) or value <= 0:
        raise BacktestRuntimeError("backtest_held_or_traded_security_price_is_invalid")
    return value


def _price_by_date(panel: pd.DataFrame, session: date, field: str) -> float:
    try:
        value = float(panel.at[pd.Timestamp(session), field])
    except KeyError as error:
        raise BacktestRuntimeError(f"backtest_benchmark_is_unpriced:{session}") from error
    if not np.isfinite(value) or value <= 0:
        raise BacktestRuntimeError("backtest_benchmark_price_is_invalid")
    return value


def _validate_result(path: pd.DataFrame, *, expected_id: uuid.UUID) -> None:
    if path.empty or path.duplicated(["experiment_run_id", "session_date"]).any():
        raise BacktestRuntimeError("backtest_result_primary_key_is_empty_or_duplicated")
    if set(path["experiment_run_id"]) != {str(expected_id)}:
        raise BacktestRuntimeError("backtest_result_identity_differs_from_rows")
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


__all__ = [
    "BacktestExecutionStats",
    "BacktestRunRequest",
    "BacktestRuntime",
    "BacktestRuntimeError",
    "BacktestRuntimeResult",
]
