"""Shared legal-window projection; selection qualification never sets valuation end."""

from style_rotation.experiment.run_context import ResolvedRunWindow


def resolve_readiness_window(
    *,
    sessions,
    start_qualified,
    benchmark_days,
    factor_history_sessions,
    history_start=None,
    coverage_end=None,
    requested_start=None,
    requested_end=None,
):
    if not sessions or sessions != tuple(sorted(set(sessions))):
        raise ValueError("framework_calendar_sessions_invalid")
    if not start_qualified or any(len(t) != len(sessions) for t in start_qualified):
        raise ValueError("framework_readiness_axis_mismatch")
    if factor_history_sessions < 0 or factor_history_sessions >= len(sessions):
        raise ValueError("framework_history_insufficient")
    if not benchmark_days:
        raise ValueError("framework_benchmark_has_no_valid_prices")
    benchmark_days = frozenset(benchmark_days)
    end = min(coverage_end or sessions[-1], sessions[-1], max(benchmark_days))
    earliest = next(
        (
            i
            for i, day in enumerate(sessions)
            if i >= factor_history_sessions
            and day >= min(benchmark_days)
            and all(t[i] for t in start_qualified)
        ),
        len(sessions),
    )
    if earliest + 1 >= len(sessions) or sessions[earliest + 1] > end:
        raise ValueError("framework_history_insufficient")
    first = requested_start or sessions[earliest]
    last = requested_end or end
    if first < sessions[earliest] or last > end:
        raise ValueError(f"framework_window_outside_ready_coverage:{sessions[earliest]}:{end}")
    days = tuple(day for day in sessions if first <= day <= last)
    missing = tuple(day for day in days if day not in benchmark_days)
    if missing:
        raise ValueError(f"framework_benchmark_price_gap:{missing[0]}")
    if len(days) < 2:
        raise ValueError("framework_window_needs_two_sessions")
    return ResolvedRunWindow(
        requested_start=first,
        requested_end=last,
        input_history_start=history_start or sessions[0],
        first_factor_ready_session=sessions[factor_history_sessions],
        first_model_prediction_session=days[0],
        first_decision_session=days[0],
        first_execution_session=days[1],
        last_valid_decision_session=days[-2],
        last_valid_execution_session=days[-1],
        result_end_session=days[-1],
    ), days


def resolve_unified_window(
    investments,
    *,
    benchmark_days,
    requested_start=None,
    requested_end=None,
    maintenance_stop_before=None,
):
    """Project pinned investment/source evidence, keeping every expected member.

    The caller must pass every factor/model source with its own readiness
    requirements. Heterogeneous calendars require an explicit alignment policy.
    Frozen price rows, not trade eligibility, bound the valuation endpoint.
    """
    if not investments:
        raise ValueError("unified_window_inputs_missing")
    sessions = investments[0].qualification.sessions
    session_set = frozenset(sessions)
    ends = []
    for resolved in investments:
        q = resolved.qualification
        if q.sessions != sessions:
            raise ValueError("unified_window_calendars_require_alignment")
        if tuple(i.reference.security_sid for i in resolved.asset_inputs) != tuple(
            sorted(q.selection.security_sids, key=str)
        ):
            raise ValueError("unified_window_member_inputs_incomplete")
        valid = [
            day
            for i in resolved.asset_inputs
            for day in i.valid_price_sessions
            if day in session_set
        ]
        if not valid:
            raise ValueError("unified_window_no_valuation_prices")
        # Terminal maintenance stops new targets and retains the calendar for
        # evidence-backed settlement. The execution engine still rejects missing
        # held-asset valuations; this does not manufacture prices or status.
        if maintenance_stop_before is not None:
            required = [d for d in sessions if d < maintenance_stop_before]
            if required and max(valid) < required[-1]:
                raise ValueError("maintenance_prices_missing_before_terminal_cutoff")
            ends.append(sessions[-1])
        else:
            ends.append(max(valid))
    return resolve_readiness_window(
        sessions=sessions,
        start_qualified=tuple(i.qualification.timeline.start_qualified for i in investments),
        benchmark_days=benchmark_days,
        factor_history_sessions=max(i.qualification.factor_history_sessions for i in investments),
        coverage_end=min(ends),
        requested_start=requested_start,
        requested_end=requested_end,
    )
