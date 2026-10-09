from dataclasses import replace
from datetime import date, timedelta
from uuid import UUID

import pytest

from style_rotation.data.asset_availability import (
    AssetAvailability,
    AssetAvailabilityRead,
    AssetAvailabilityReference,
)
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.experiment.unified_eligibility import (
    ResolvedInvestmentEligibility,
    qualify_investment,
)
from style_rotation.experiment.window import resolve_readiness_window, resolve_unified_window

D = tuple(date(2026, 1, 1) + timedelta(days=i) for i in range(12))
A, B = UUID(int=1), UUID(int=2)


def evidence(*, late=False, blocked=False, missing=False, history=2, model=1):
    selection = InvestmentScope("manual_members", security_sids=(A, B)).timeline(
        None, start=D[0], end=D[-1]
    )
    inputs = []
    for sid in (A, B):
        valid = () if missing and sid == B else D[2:] if late and sid == B else D
        tradable = valid[:5] if blocked else valid
        ref = AssetAvailabilityReference(sid, None, None)
        availability = AssetAvailability(sid, ref.fingerprint, valid, tradable)
        inputs.append(AssetAvailabilityRead(ref, availability, valid, (), ()))
    q = qualify_investment(
        selection,
        tuple(i.availability for i in inputs),
        sessions=D,
        factor_history_sessions=history,
        model_readiness_sessions=model,
    )
    return ResolvedInvestmentEligibility(q, tuple(inputs))


def test_manual_default_waits_for_all_assets_and_model_then_uses_latest_prices():
    window, days = resolve_unified_window((evidence(late=True),), benchmark_days=D)
    assert window.first_decision_session == D[5]
    assert window.result_end_session == D[-1]
    assert window.input_history_start == D[0]
    assert window.first_factor_ready_session == D[2]
    assert days == D[5:]


def test_later_trade_block_does_not_truncate_valuation_end():
    item = evidence(blocked=True)
    assert not item.qualification.timeline.decision_qualified[-1]
    window, _ = resolve_unified_window((item,), benchmark_days=D)
    assert window.result_end_session == D[-1]


def test_all_declared_sources_constrain_start_and_actual_price_end():
    first, second = evidence(), evidence(history=4, model=2)
    second = replace(
        second,
        asset_inputs=tuple(replace(i, valid_price_sessions=D[:-2]) for i in second.asset_inputs),
    )
    window, _ = resolve_unified_window((first, second), benchmark_days=D)
    assert window.first_decision_session == D[6]
    assert window.result_end_session == D[-3]
    with pytest.raises(ValueError, match="outside_ready_coverage"):
        resolve_unified_window((first, second), benchmark_days=D, requested_end=D[-1])


def test_absent_member_cannot_be_removed_to_create_a_legal_start():
    item = evidence(missing=True)
    with pytest.raises(ValueError, match="history_insufficient"):
        resolve_unified_window((item,), benchmark_days=D)
    with pytest.raises(ValueError, match="member_inputs_incomplete"):
        resolve_unified_window(
            (replace(item, asset_inputs=item.asset_inputs[:1]),), benchmark_days=D
        )


def test_benchmark_interior_gap_is_not_silently_skipped():
    with pytest.raises(ValueError, match="benchmark_price_gap"):
        resolve_unified_window((evidence(),), benchmark_days=D[:7] + D[8:])
    window, _ = resolve_unified_window((evidence(),), benchmark_days=D[:-2])
    assert window.result_end_session == D[-3]


def test_insufficient_factor_history_has_clear_error_in_shared_default_path():
    with pytest.raises(ValueError, match="history_insufficient"):
        resolve_readiness_window(
            sessions=D,
            start_qualified=((True,) * len(D),),
            benchmark_days=D,
            factor_history_sessions=100,
        )


def test_different_calendars_require_explicit_alignment():
    item = evidence()
    other = replace(item, qualification=replace(item.qualification, sessions=D[:-1]))
    with pytest.raises(ValueError, match="calendars_require_alignment"):
        resolve_unified_window((item, other), benchmark_days=D)


def test_terminal_maintenance_keeps_settlement_axis_but_never_bridges_preterminal_gap():
    item = evidence()
    item = replace(
        item, asset_inputs=tuple(replace(i, valid_price_sessions=D[:-3]) for i in item.asset_inputs)
    )
    normal, _ = resolve_unified_window((item,), benchmark_days=D)
    assert normal.result_end_session == D[-4]
    maintenance, _ = resolve_unified_window(
        (item,), benchmark_days=D, maintenance_stop_before=D[-3]
    )
    assert maintenance.result_end_session == D[-1]
    with pytest.raises(ValueError, match="prices_missing_before_terminal"):
        resolve_unified_window((item,), benchmark_days=D, maintenance_stop_before=D[-2])
