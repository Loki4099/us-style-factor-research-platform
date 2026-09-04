from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import cast

import pandas as pd
import pytest

from style_rotation.experiment.backtest_runtime import (
    BacktestRuntimeError,
    _apply_lifecycle_settlements,
    _is_tradable,
    _market_panel,
    _require_frozen_evidence,
    _strategy_execution_target,
)
from style_rotation.experiment.run_context import RunLifecycleEvent, RunSecurityEligibility
from style_rotation.strategy.defense import (
    RelativeStrengthWeeklyScore,
    evaluate_relative_strength_path,
)
from style_rotation.strategy.runtime import StrategyRankedCandidate, StrategyTargetDecision


def test_relative_strength_defense_uses_pre_year_history_and_half_risk_budget() -> None:
    start = date(2023, 1, 6)
    scores = tuple(
        RelativeStrengthWeeklyScore(
            signal_date=start + timedelta(days=7 * index),
            execution_date=start + timedelta(days=7 * index + 3),
            input_known_at=datetime.combine(
                start + timedelta(days=7 * index),
                datetime.min.time(),
                tzinfo=UTC,
            ),
            risk_score=Decimal(index if index < 52 else 100 if index == 52 else -1),
        )
        for index in range(54)
    )

    decisions = evaluate_relative_strength_path(scores)

    assert len(decisions) == 3
    assert decisions[0].threshold_q75 == Decimal("27.75")
    assert decisions[0].state == "DEFENSE"
    assert decisions[0].target_risk_budget == Decimal("0.5")
    assert decisions[1].state == "DEFENSE"
    assert decisions[2].state == "NORMAL"
    assert decisions[2].target_risk_budget == Decimal("1")


def test_execution_keeps_frozen_slot_and_walks_frozen_candidate_order() -> None:
    frozen_sid, unavailable_sid, fallback_sid = (uuid.uuid4() for _ in range(3))
    session = date(2024, 2, 1)
    context = SimpleNamespace(
        security_eligibility=(
            _eligibility(
                frozen_sid,
                is_member=False,
                is_selectable=False,
                is_tradable=False,
                reason_codes=("membership_exit_while_held",),
                valuation_state="frozen_last_legal_close",
            ),
            _eligibility(
                unavailable_sid,
                is_tradable=False,
                reason_codes=("temporary_halt",),
                valuation_state="frozen_last_legal_close",
            ),
            _eligibility(fallback_sid),
        ),
        lifecycle_events=(),
    )
    candidates = tuple(
        StrategyRankedCandidate(sid, float(3 - index), index + 1, index + 1, False)
        for index, sid in enumerate((frozen_sid, unavailable_sid, fallback_sid))
    )
    decision = StrategyTargetDecision(
        decision_session=date(2024, 1, 31),
        execution_session=session,
        eligible_count=3,
        rankable_count=3,
        coverage_ratio=1.0,
        target_k=2,
        candidates=candidates,
        positions=(),
        reserve_target_weight=0.0,
    )
    market = _market_panel(
        pd.DataFrame(
            {
                "security_sid": [str(fallback_sid)],
                "session_date": [session],
                "open_adj": [1.0],
                "close_adj": [1.0],
            }
        )
    )

    target, shortfall, reasons = _strategy_execution_target(
        context=cast(object, context),  # type: ignore[arg-type]
        market=market,
        session=session,
        decision=decision,
        pretrade_weights={str(frozen_sid): 0.4},
        target_risk_weight=1.0,
    )

    assert target == {str(frozen_sid): 0.4, str(fallback_sid): 0.6}
    assert str(unavailable_sid) not in target
    assert shortfall == 0
    assert set(reasons) == {
        "frozen_holding_occupies_strategy_slot",
        "untradeable_new_candidate_skipped",
    }


def test_lifecycle_terms_replace_source_on_actual_settlement_session() -> None:
    source_sid = uuid.uuid4()
    successor_sid = uuid.uuid4()
    last_trading = date(2024, 1, 2)
    settlement = date(2024, 1, 3)
    event = RunLifecycleEvent(
        lifecycle_event_id=uuid.uuid4(),
        lifecycle_revision_id=uuid.uuid4(),
        security_sid=source_sid,
        event_type="stock_merger",
        known_at=datetime(2024, 1, 3, tzinfo=UTC),
        effective_session=settlement,
        last_trading_session=last_trading,
        settlement_session=settlement,
        settlement_document={
            "settlement_leg_count": 2,
            "settlement_legs": [
                {
                    "leg_kind": "cash",
                    "currency": "USD",
                    "valuation_policy": "fixed_cash",
                    "target_security_id": None,
                    "quantity_per_source_share": None,
                    "cash_amount_per_source_share": "50",
                },
                {
                    "leg_kind": "successor_security",
                    "currency": None,
                    "valuation_policy": "successor_market_value",
                    "target_security_id": str(successor_sid),
                    "quantity_per_source_share": "0.5",
                    "cash_amount_per_source_share": None,
                },
            ],
        },
        evidence_fingerprint="a" * 64,
    )
    context = SimpleNamespace(security_eligibility=(), lifecycle_events=(event,))
    market = _market_panel(
        pd.DataFrame(
            {
                "security_sid": [str(source_sid), str(successor_sid)],
                "session_date": [last_trading, settlement],
                "open_adj": [1.0, 1.0],
                "close_adj": [1.0, 1.0],
                "close_as_traded": [100.0, 120.0],
            }
        )
    )

    notionals, reserve, settled = _apply_lifecycle_settlements(
        context=cast(object, context),  # type: ignore[arg-type]
        market=market,
        session=settlement,
        close_notionals={str(source_sid): 0.5},
        reserve_notional=0.1,
    )

    assert settled == 1
    assert str(source_sid) not in notionals
    assert notionals[str(successor_sid)] == pytest.approx(0.3)
    assert reserve == pytest.approx(0.35)
    assert _is_tradable(cast(object, context), str(source_sid), last_trading)  # type: ignore[arg-type]
    assert not _is_tradable(cast(object, context), str(source_sid), settlement)  # type: ignore[arg-type]
    _require_frozen_evidence(cast(object, context), str(source_sid), settlement)  # type: ignore[arg-type]
    with pytest.raises(BacktestRuntimeError, match="lacks_evidence"):
        _require_frozen_evidence(  # type: ignore[arg-type]
            cast(object, context),
            str(source_sid),
            settlement + timedelta(days=1),
        )


def _eligibility(
    security_sid: uuid.UUID,
    *,
    is_member: bool = True,
    is_selectable: bool = True,
    is_tradable: bool = True,
    reason_codes: tuple[str, ...] = (),
    valuation_state: str = "system_total_return_close_available",
) -> RunSecurityEligibility:
    return RunSecurityEligibility(
        security_sid=security_sid,
        listing_sid=uuid.uuid4(),
        security_key=f"test:{security_sid}",
        asset_class="equity",
        instrument_type="common_stock",
        calendar_key="XNYS",
        effective_from=date(2024, 1, 1),
        effective_to=None,
        is_member=is_member,
        is_warmup_ready=True,
        is_selectable=is_selectable,
        is_tradable=is_tradable,
        valuation_state=valuation_state,
        reason_codes=reason_codes,
    )
