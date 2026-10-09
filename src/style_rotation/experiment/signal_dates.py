"""Trading-calendar decision dates, independent of valuation dates."""

from datetime import timedelta


def decision_days(market, frequencies, start, end):
    from style_rotation.data.calendar import XNYSCalendarGenerator, XSHGCalendarGenerator
    from style_rotation.strategy.framework_runtime import _due

    generator = XSHGCalendarGenerator() if market == "CN" else XNYSCalendarGenerator()
    days = [x.session_date for x in generator.generate(start, end + timedelta(days=45)).sessions]
    return [
        d
        for d, n in zip(days[:-1], days[1:], strict=True)
        if d <= end and any(_due(d, n, f) for f in frequencies)
    ]


def reference_valuation_end(covered, limit, market, frequencies):
    """A reference is needed on signal days; never synthesize missing observations."""
    due = decision_days(market, frequencies, covered + timedelta(days=1), limit)
    return min(limit, due[0] - timedelta(days=1)) if due else limit


def factor_signal_ends(selection, end, market):
    result = {}
    for branch in selection.branches:
        due = decision_days(market, branch.frequencies, end - timedelta(days=62), end)
        if not due:
            raise ValueError("factor_signal_period_unavailable")
        for factor in branch.signals.factors:
            result[factor.factor_id] = max(result.get(factor.factor_id, due[-1]), due[-1])
    return result
