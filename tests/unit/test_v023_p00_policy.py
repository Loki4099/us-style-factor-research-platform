from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from style_rotation.runtime.runtime_contract import V022RuntimeContractError
from style_rotation.strategy.p00_policy import P00WeeklyScore, evaluate_p00_path


def _scores() -> tuple[P00WeeklyScore, ...]:
    start = date(2019, 1, 4)
    rows = []
    for index in range(130):
        signal = start + timedelta(days=7 * index)
        execution = signal + timedelta(days=3)
        score = Decimal(index % 20) / Decimal(100)
        rows.append(
            P00WeeklyScore(
                signal,
                execution,
                datetime.combine(signal, datetime.min.time(), UTC),
                score,
            )
        )
    return tuple(rows)


def test_p00_uses_only_pre_year_pre_purge_scores_for_linear_q75() -> None:
    rows = _scores()
    decisions = evaluate_p00_path(rows)

    first_2020 = next(item for item in decisions if item.execution_date.year == 2020)
    first_index = next(
        index for index, item in enumerate(rows) if item.execution_date.year == 2020
    )
    training = sorted(item.risk_score for item in rows[: first_index - 13])
    position = Decimal("0.75") * Decimal(len(training) - 1)
    lower = int(position)
    expected = training[lower] + (training[lower + 1] - training[lower]) * (
        position - Decimal(lower)
    )

    assert first_2020.threshold_q75 == expected


def test_p00_is_risk_first_then_clears_after_one_scheduled_week() -> None:
    decisions = evaluate_p00_path(_scores())
    risk = next(item for item in decisions if item.risk_high)
    risk_index = decisions.index(risk)
    clear = next(item for item in decisions[risk_index + 1 :] if not item.risk_high)

    assert risk.state == "DEFENSE"
    assert risk.target_risk_budget == Decimal("0.5")
    assert clear.state == "NORMAL"
    assert clear.transition_reason == "risk_clear"
    assert clear.target_risk_budget == Decimal(1)


def test_p00_rejects_parameter_drift() -> None:
    with pytest.raises(V022RuntimeContractError, match="q75"):
        evaluate_p00_path(_scores(), purge_scheduled_weeks=12)
