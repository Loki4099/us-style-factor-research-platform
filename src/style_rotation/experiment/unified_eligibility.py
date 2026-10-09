"""Asset availability is independent of membership and strategy qualification."""

from bisect import bisect_left
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import date
from threading import RLock
from weakref import ref

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_availability import (
    AssetAvailability as AssetAvailability,
)
from style_rotation.data.asset_availability import (
    AssetAvailabilityRead,
    AssetAvailabilityReference,
    read_availability,
)
from style_rotation.data.membership_history import InvestmentTimeline
from style_rotation.experiment.asset_eligibility import (
    AssetEligibilityError,
    AssetEligibilityTimeline,
    _consecutive_readiness,
    _decision_is_qualified,
    _dynamic_population_is_qualified,
    _member_coverage,
)


@dataclass(frozen=True)
class QualifiedInvestment:
    selection: InvestmentTimeline
    availability: tuple[AssetAvailability, ...]
    sessions: tuple[date, ...]
    factor_history_sessions: int
    model_readiness_sessions: int
    timeline: AssetEligibilityTimeline

    @property
    def fingerprint(self):
        return sha256_hexdigest(self)


_qualification_cache = OrderedDict()
_qualification_lock = RLock()


def qualify_investment(selection, availability, **policy):
    # These records and axes are immutable. Weak values reuse admission/replay in
    # one live context without retaining completed experiments or caching heads.
    availability = tuple(availability)
    key = (id(selection), tuple(id(a) for a in availability), tuple(sorted(policy.items())))
    with _qualification_lock:
        saved = _qualification_cache.get(key)
        value = saved() if saved is not None else None
        if value is not None and value.selection is selection:
            originals = {id(a) for a in value.availability}
            if originals == {id(a) for a in availability}:
                _qualification_cache.move_to_end(key)
                return value
    value = _qualify_investment(selection, availability, **policy)
    with _qualification_lock:
        _qualification_cache[key] = ref(value)
        while len(_qualification_cache) > 128:
            _qualification_cache.popitem(last=False)
    return value


def _qualify_investment(
    selection,
    availability,
    *,
    sessions,
    factor_history_sessions,
    model_readiness_sessions,
    minimum_strategy_population=1,
    minimum_member_coverage_ratio=1.0,
    minimum_factor_coverage_ratio=1.0,
):
    """Use pre-membership price history, but admit only dated selected members.

    Missing securities remain in the expected population. A suspension can
    preserve price warm-up; a missing usable observation breaks it. Neither
    condition is inferred to be an index exit or a delisting.
    """
    if not sessions or sessions != tuple(sorted(set(sessions))) or factor_history_sessions < 0:
        raise AssetEligibilityError("asset_eligibility_sessions_or_history_is_invalid")
    if sessions[0] < selection.start or sessions[-1] > selection.end:
        raise AssetEligibilityError("asset_eligibility_outside_selection_window")
    if minimum_strategy_population < 1 or not 0 <= minimum_member_coverage_ratio <= 1:
        raise AssetEligibilityError("asset_eligibility_population_is_invalid")
    if not 0 < minimum_factor_coverage_ratio <= 1:
        raise AssetEligibilityError("asset_eligibility_factor_coverage_is_invalid")
    sources = {a.security_sid: a for a in availability}
    if len(sources) != len(availability):
        raise AssetEligibilityError("duplicate_asset_availability")
    selected = selection.security_sids
    if not selected:
        raise AssetEligibilityError("asset_eligibility_security_ids_are_invalid")
    if set(sources) - set(selected):
        raise AssetEligibilityError("asset_availability_outside_selection")
    manual = selection.membership_reference is None
    if manual and minimum_strategy_population > len(selected):
        raise AssetEligibilityError("asset_subset_is_smaller_than_strategy_population")
    members = tuple(frozenset(selection.members(day)) for day in sessions)
    expected = tuple(len(values) for values in members)
    active, ready = [0] * len(sessions), [0] * len(sessions)
    for sid in selected:
        source = sources.get(sid)
        usable = set(source.usable_sessions) if source else set()
        tradable = set(source.tradable_sessions) if source else set()
        streak = 0
        for index, day in enumerate(sessions):
            streak = streak + 1 if day in usable else 0
            if day not in usable or day not in tradable or sid not in members[index]:
                continue
            active[index] += 1
            if streak > factor_history_sessions:
                ready[index] += 1
    if manual:
        start = _consecutive_readiness(
            tuple(a == r == len(selected) for a, r in zip(active, ready, strict=True)),
            required_sessions=model_readiness_sessions,
        )
        decisions = tuple(
            _decision_is_qualified(
                active_count=a,
                factor_ready_count=r,
                minimum_population=minimum_strategy_population,
                minimum_factor_coverage_ratio=minimum_factor_coverage_ratio,
            )
            for a, r in zip(active, ready, strict=True)
        )
    else:
        model_ready = _consecutive_readiness(
            tuple(r >= minimum_strategy_population for r in ready),
            required_sessions=model_readiness_sessions,
        )
        start = tuple(
            ok and _member_coverage(a, e) >= minimum_member_coverage_ratio
            for ok, a, e in zip(model_ready, active, expected, strict=True)
        )
        decisions = tuple(
            _dynamic_population_is_qualified(
                active_count=a,
                factor_ready_count=r,
                expected_member_count=e,
                minimum_population=minimum_strategy_population,
                minimum_member_coverage_ratio=minimum_member_coverage_ratio,
                minimum_factor_coverage_ratio=minimum_factor_coverage_ratio,
            )
            for a, r, e in zip(active, ready, expected, strict=True)
        )
    timeline = AssetEligibilityTimeline(
        algorithm_key="fixed_asset_selection_v030" if manual else "dynamic_asset_membership_v030",
        selected_security_count=len(selected),
        minimum_strategy_population=minimum_strategy_population,
        minimum_member_coverage_ratio=1.0 if manual else minimum_member_coverage_ratio,
        minimum_factor_coverage_ratio=minimum_factor_coverage_ratio,
        active_counts=tuple(active),
        factor_ready_counts=tuple(ready),
        expected_member_counts=expected,
        start_qualified=start,
        decision_qualified=decisions,
    )
    return QualifiedInvestment(
        selection,
        tuple(sorted(availability, key=lambda a: str(a.security_sid))),
        sessions,
        factor_history_sessions,
        model_readiness_sessions,
        timeline,
    )


@dataclass(frozen=True)
class ResolvedInvestmentEligibility:
    qualification: QualifiedInvestment
    asset_inputs: tuple[AssetAvailabilityRead, ...]


def resolve_investment_eligibility(
    assets,
    selection,
    status_references=None,
    *,
    known_at,
    sessions,
    factor_history_sessions,
    model_readiness_sessions,
    **quality,
):
    """Candidate compiler input: pin unified prices and explicit status evidence.

    Missing price heads keep their members in the denominator. Other errors
    (corruption, identity ambiguity, source failures) must never become absence.
    Existing compiled results can replay their asset_inputs without reading heads.
    """
    if known_at.utcoffset() is None:
        raise ValueError("asset_availability_known_at_naive")
    if not sessions or sessions != tuple(sorted(set(sessions))):
        raise ValueError("asset_availability_sessions_not_canonical")
    if sessions[0] < selection.start or sessions[-1] > selection.end:
        raise ValueError("asset_eligibility_outside_selection_window")
    prepare = getattr(assets, "prepare_references", None)
    if callable(prepare):
        prepare(selection.security_sids, as_of=sessions[-1], known_at=known_at)
    if status_references is None:
        collected = []
        for sid in sorted(selection.security_sids, key=str):
            try:
                collected.append(assets.status_reference(sid))
            except LookupError as error:
                if error.args != ("asset_status_head_missing",):
                    raise
        status_references = tuple(collected)
    statuses = {s.security_sid: s for s in status_references}
    if len(statuses) != len(status_references):
        raise ValueError("duplicate_asset_status_reference")
    if set(statuses) - set(selection.security_sids):
        raise ValueError("asset_status_outside_selection")
    if any(s.knowledge_cutoff > known_at for s in statuses.values()):
        raise ValueError("asset_status_newer_than_knowledge_cutoff")
    if (
        selection.membership_reference is not None
        and selection.membership_reference.knowledge_cutoff_at > known_at
    ):
        raise ValueError("membership_newer_than_knowledge_cutoff")
    references = []
    for sid in sorted(selection.security_sids, key=str):
        try:
            price = assets.security_reference(sid, as_of=sessions[-1], known_at=known_at)
        except LookupError as error:
            if error.args != ("security_history_missing",):
                raise
            price = None
        if price is not None:
            # Query wall clock is not a source revision.
            admitted = max(
                [
                    *(p.knowledge_cutoff_at for p in price.parts),
                    *(h.knowledge_cutoff_at for p in price.parts for h in p.history),
                    *(i.known_at for i in price.identities),
                    *(t.known_at for t in price.listing_transitions),
                    *(t.known_at for t in price.distributions),
                    *(t.child_price_known_at for t in price.distributions),
                ]
            )
            if admitted > known_at:
                raise ValueError("asset_price_newer_than_knowledge_cutoff")
            price = replace(price, knowledge_cutoff=admitted)
        reference = AssetAvailabilityReference(sid, price, statuses.get(sid))
        references.append(reference)
    batch_reader = getattr(assets, "availability_many", None)
    inputs = (
        batch_reader(references, sessions=sessions)
        if callable(batch_reader)
        else tuple(
            read_availability(assets, reference, sessions=sessions) for reference in references
        )
    )
    qualification = qualify_investment(
        selection,
        tuple(i.availability for i in inputs),
        sessions=sessions,
        factor_history_sessions=factor_history_sessions,
        model_readiness_sessions=model_readiness_sessions,
        **quality,
    )
    return ResolvedInvestmentEligibility(qualification, tuple(inputs))


def replay_investment_eligibility(assets, resolved):
    """Read fixed evidence only and reject a compiled projection that cannot replay."""
    q = resolved.qualification
    refs = tuple(i.reference for i in resolved.asset_inputs)
    if tuple(r.security_sid for r in refs) != tuple(sorted(q.selection.security_sids, key=str)):
        raise ValueError("investment_input_security_scope_differs")
    batch_reader = getattr(assets, "availability_many", None)
    inputs = (
        batch_reader(refs, sessions=q.sessions)
        if callable(batch_reader)
        else tuple(read_availability(assets, r, sessions=q.sessions) for r in refs)
    )
    result = qualify_investment(
        q.selection,
        tuple(i.availability for i in inputs),
        sessions=q.sessions,
        factor_history_sessions=q.factor_history_sessions,
        model_readiness_sessions=q.model_readiness_sessions,
        minimum_strategy_population=q.timeline.minimum_strategy_population,
        minimum_member_coverage_ratio=q.timeline.minimum_member_coverage_ratio,
        minimum_factor_coverage_ratio=q.timeline.minimum_factor_coverage_ratio,
    )
    replayed = ResolvedInvestmentEligibility(result, inputs)
    if replayed != resolved:
        raise ValueError("investment_input_projection_changed")
    return replayed


def require_current_investment_inputs(assets, resolved):
    """Check source heads before submission; never used to replay a completed run."""
    membership = resolved.qualification.selection.membership_reference
    if membership is not None and assets.membership_reference(membership.universe_id) != membership:
        raise ValueError("investment_membership_changed_recompile")
    batch = getattr(assets, "status_references", None)
    sids = tuple(item.reference.security_sid for item in resolved.asset_inputs)
    statuses = batch(sids) if callable(batch) else None
    if statuses is not None and set(statuses) != set(sids):
        raise ValueError("investment_status_scope_changed_recompile")
    for item in resolved.asset_inputs:
        if item.reference.price is None:
            from datetime import UTC, datetime

            try:
                assets.security_reference(
                    item.reference.security_sid,
                    as_of=resolved.qualification.sessions[-1],
                    known_at=datetime.now(UTC),
                )
            except LookupError as error:
                if error.args != ("security_history_missing",):
                    raise
            else:
                raise ValueError("investment_price_changed_recompile")
        try:
            current = (
                statuses[item.reference.security_sid]
                if statuses is not None
                else assets.status_reference(item.reference.security_sid)
            )
        except LookupError as error:
            if error.args != ("asset_status_head_missing",):
                raise
            current = None
        if current != item.reference.status:
            raise ValueError("investment_status_changed_recompile")


def eligible_investment_sessions(resolved, *, sessions=None):
    """Per-asset decision candidates; feature warm-up and held exits are separate."""
    q = resolved.qualification
    requested = q.sessions if sessions is None else tuple(sessions)
    # Daily model grids call this once per session. Rebuilding every asset's
    # decades-long date sets for each single day was quadratic in history length.
    single_day = len(requested) == 1
    known_sessions = q.sessions if single_day else frozenset(q.sessions)

    def contains(days, day):
        if not single_day:
            return day in days
        position = bisect_left(days, day)
        return position < len(days) and days[position] == day

    intervals = {}
    for interval in q.selection.intervals:
        intervals.setdefault(interval.security_sid, []).append(interval)
    result = {}
    for item in resolved.asset_inputs:
        sid = item.reference.security_sid
        usable = (
            item.availability.usable_sessions
            if single_day
            else set(item.availability.usable_sessions)
        )
        tradable = (
            item.availability.tradable_sessions
            if single_day
            else set(item.availability.tradable_sessions)
        )
        member_intervals = intervals.get(sid, ())
        result[sid] = frozenset(
            day
            for day in requested
            if contains(known_sessions, day)
            and contains(usable, day)
            and contains(tradable, day)
            and any(
                i.effective_from <= day and (i.effective_to is None or day < i.effective_to)
                for i in member_intervals
            )
        )
    return result
