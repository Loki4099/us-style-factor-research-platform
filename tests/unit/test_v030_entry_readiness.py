from datetime import date
from types import SimpleNamespace

from style_rotation.experiment.framework_runtime import factor_ready_subjects


def test_frozen_legacy_context_retains_original_entry_warmup_semantics():
    def state(sid, start, end=None):
        return SimpleNamespace(
            security_sid=sid, effective_from=start, effective_to=end, population_available=True
        )

    days = [date(2026, 7, d) for d in (1, 2, 6, 7, 8)]
    inputs = SimpleNamespace(
        context=SimpleNamespace(
            security_asset_states=(
                state("continuous", days[0]),
                state("new", days[3]),
                state("reentry", days[0], days[2]),
                state("reentry", days[3]),
            )
        )
    )
    ready = factor_ready_subjects(inputs, days, 2)
    assert ready[days[2]] == {"continuous"}
    assert ready[days[-1]] == {"continuous"}
    short = factor_ready_subjects(inputs, days, 1)
    assert short[days[-1]] == {"continuous", "new", "reentry"}


def test_unified_price_history_is_independent_of_entry_and_suspension():
    from datetime import timedelta
    from style_rotation.strategy.framework_runtime import cross_sectional_eligible
    import pandas as pd

    days = tuple(date(2026, 1, 1) + timedelta(days=i) for i in range(8))

    def item(sid, usable, tradable):
        return SimpleNamespace(
            reference=SimpleNamespace(security_sid=sid),
            availability=SimpleNamespace(usable_sessions=usable, tradable_sessions=tradable),
        )

    intervals = tuple(
        SimpleNamespace(security_sid=sid, effective_from=start, effective_to=end)
        for sid, start, end in [
            ("entry", days[3], None),
            ("reentry", days[0], days[3]),
            ("reentry", days[4], None),
            ("new", days[3], None),
            ("gap", days[0], None),
            ("suspended", days[0], None),
        ]
    )
    unified = SimpleNamespace(
        qualification=SimpleNamespace(
            sessions=days, selection=SimpleNamespace(intervals=intervals)
        ),
        asset_inputs=(
            item("entry", days, days),
            item("reentry", days, days),
            item("new", days[3:], days),
            item("gap", days[:3] + days[4:], days),
            item("suspended", days, days[:3] + days[4:]),
        ),
    )
    inputs = SimpleNamespace(context=SimpleNamespace(unified_investment=unified))
    ready = factor_ready_subjects(inputs, list(days), 2)
    assert ready[days[3]] == {"entry", "reentry", "suspended"}
    assert ready[days[4]] == {"entry", "reentry", "suspended"}
    assert ready[days[5]] == {"entry", "reentry", "suspended", "new"}
    assert ready[days[6]] == {"entry", "reentry", "suspended", "new", "gap"}
    # Requesting only the last decision must still use pinned pre-decision history.
    assert factor_ready_subjects(inputs, [days[4]], 2)[days[4]] == ready[days[4]]
    frame = pd.DataFrame(
        {
            "security_sid": ["entry", "reentry", "new", "gap", "suspended"],
            "factor_history_ready": [True, True, False, False, True],
        }
    )
    assert cross_sectional_eligible(inputs, days[3], frame) == {"entry"}
    assert cross_sectional_eligible(inputs, days[4], frame) == {"entry", "reentry", "suspended"}
