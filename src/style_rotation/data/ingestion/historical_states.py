"""Build historical membership tails without equating index exit with liquidation."""

from collections import defaultdict
from dataclasses import replace
from datetime import timedelta

from style_rotation.data.baseline import ResearchAssetStateRow


def extend_historical_states(prior, memberships, listings, *, cutoff, target, admissions):
    """Keep old states intact; explicitly cover holdings after each new exit.

    listings pins one verified valuation coordinate per security. Admissions are
    reviewed new/re-entry dates, not every security in the membership catalogue.
    Prices and quarantine must be verified separately before publication.
    """
    if target <= cutoff:
        raise ValueError("historical_tail_target_must_advance")
    start, end = cutoff + timedelta(days=1), target + timedelta(days=1)
    by_security = defaultdict(list)
    result = []
    for state in prior:
        if state.effective_from is None or state.effective_to is None:
            raise ValueError("historical_tail_requires_bounded_prior_states")
        if state.effective_from >= state.effective_to or state.effective_to > start:
            raise ValueError("historical_tail_invalid_prior_boundary")
        by_security[state.security_sid].append(state)
        result.append(state)
    for rows in by_security.values():
        rows.sort(key=lambda s: s.effective_from)
        if any(a.effective_to > b.effective_from for a, b in zip(rows, rows[1:], strict=False)):
            raise ValueError("historical_tail_overlapping_prior_states")
    active = {sid: rows[-1] for sid, rows in by_security.items() if rows[-1].effective_to == start}
    for sid in sorted(set(active) | set(admissions), key=str):
        if sid not in listings:
            raise ValueError("historical_tail_listing_not_verified")
        member_ranges = sorted(memberships.get(sid, ()), key=lambda r: r[0])
        if not member_ranges or any(
            a is None or (b is not None and a >= b) for a, b in member_ranges
        ):
            raise ValueError("historical_tail_invalid_member_ranges")
        if any(
            b is None or b > c
            for (_, b), (c, _) in zip(member_ranges, member_ranges[1:], strict=False)
        ):
            raise ValueError("historical_tail_overlapping_membership")
        admission = admissions.get(sid)
        if admission is not None and (
            not start <= admission <= target or not any(a == admission for a, _ in member_ranges)
        ):
            raise ValueError("historical_tail_admission_not_reviewed_member_entry")
        begins = start if sid in active else admission
        if begins is None:
            raise ValueError("historical_tail_admission_required")
        if sid in active:
            template = active[sid]
            if template.listing_sid != listings[sid]:
                raise ValueError("historical_tail_prior_coordinate_changed")
        else:
            template = ResearchAssetStateRow(sid, listings[sid], begins, end)
        boundaries = sorted(
            {begins, end}
            | {
                d
                for interval in member_ranges
                for d in interval
                if d is not None and begins < d < end
            }
        )
        for lo, hi in zip(boundaries, boundaries[1:], strict=False):
            member = any(a <= lo and (b is None or lo < b) for a, b in member_ranges)
            reasons = set(template.reason_codes) - {"historical_member_exit_holding_only"}
            if not member:
                reasons.add("historical_member_exit_holding_only")
            result.append(
                replace(
                    template,
                    effective_from=lo,
                    effective_to=hi,
                    is_member=member,
                    reason_codes=tuple(sorted(reasons)),
                )
            )
    return tuple(sorted(result, key=lambda s: (str(s.security_sid), s.effective_from)))


def audit_state_price_coverage(states, prices, sessions, *, cutoff):
    """Check actual valuation days, including nonmember holdings; never forward-fill."""
    import numpy as np
    import pandas as pd

    frame = prices.copy()
    frame["session_date"] = pd.to_datetime(frame.session_date).dt.date
    frame["listing_sid"] = frame.listing_sid.astype(str)
    if frame.duplicated(["listing_sid", "session_date"]).any():
        raise ValueError("historical_tail_duplicate_price")
    values = pd.to_numeric(frame.close_as_traded, errors="coerce")
    valid = frame.loc[np.isfinite(values) & values.gt(0)]
    seen = {sid: set(rows.session_date) for sid, rows in valid.groupby("listing_sid")}
    missing = []
    frozen = []
    for state in states:
        days = [
            d for d in sessions if d > cutoff and state.effective_from <= d < state.effective_to
        ]
        if not days:
            continue
        available = seen.get(str(state.listing_sid), set())
        if not state.has_usable_market_data and not state.is_tradable:
            if not state.valuation_state or not state.reason_codes:
                raise ValueError("historical_tail_freeze_requires_evidence")
            if not any(d < state.effective_from for d in available):
                raise ValueError("historical_tail_freeze_has_no_legal_prior_mark")
            frozen.append(dict(security_sid=str(state.security_sid), sessions=len(days)))
            continue
        for day in sorted(set(days) - available):
            missing.append(
                dict(
                    security_sid=str(state.security_sid),
                    listing_sid=str(state.listing_sid),
                    session_date=str(day),
                    is_member=state.is_member,
                )
            )
    return dict(missing=missing, frozen=frozen)
