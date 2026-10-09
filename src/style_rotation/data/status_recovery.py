"""Evidence-based recovery of administrative missing-data quarantines only."""

import json
from dataclasses import asdict, replace
from datetime import timedelta
from uuid import NAMESPACE_URL, uuid5

import pandas as pd
from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_availability import AssetStatusReference

RECOVERED = "reviewed_market_data_recovery"


def _has_contiguous_trading_baseline(intervals, frozen):
    """Only walk adjacent administrative quarantines back to an admitted baseline.

    An older positive assertion cannot bridge unknown days, a suspension or any
    differently reasoned restriction. This grants nothing beyond frozen evidence.
    """
    by_stop = {i.effective_to: i for i in intervals}
    cursor = frozen.effective_from
    while cursor in by_stop:
        previous = by_stop[cursor]
        if not previous.quarantined:
            return (
                previous.data_admitted and previous.has_usable_market_data and previous.is_tradable
            )
        if (
            previous.data_admitted
            or previous.has_usable_market_data
            or previous.is_tradable
            or set(previous.reason_codes)
            - {"research_data_quarantine", "historical_member_exit_holding_only"}
        ):
            return False
        cursor = previous.effective_from
    return False


def recovery_proposal(status, price, frame, *, sessions, calendar_evidence):
    frozen = tuple(i for i in status.intervals if i.quarantined)
    if not frozen:
        raise ValueError("asset_recovery_no_quarantine")
    if price.security_sid != status.security_sid:
        raise ValueError("asset_recovery_identity_mismatch")
    if not sessions or sessions != tuple(sorted(set(sessions))):
        raise ValueError("asset_recovery_calendar_invalid")
    if not calendar_evidence:
        raise ValueError("asset_recovery_calendar_evidence_missing")
    for i in frozen:
        if set(i.reason_codes) - {
            "research_data_quarantine",
            "historical_member_exit_holding_only",
        }:
            raise ValueError("asset_recovery_not_only_data_quarantine")
        if i.data_admitted or i.has_usable_market_data or i.is_tradable:
            raise ValueError("asset_recovery_quarantine_flags_conflict")
        if not _has_contiguous_trading_baseline(status.intervals, i):
            raise ValueError("asset_recovery_prior_trading_evidence_missing")
    start = min(i.effective_from for i in frozen)
    stop = max(i.effective_to for i in frozen)
    from style_rotation.data.calendar import XNYSCalendarGenerator, XSHGCalendarGenerator

    generators = {"XNYS": XNYSCalendarGenerator, "XSHG": XSHGCalendarGenerator}
    key = calendar_evidence.get("calendar_key")
    if key not in generators:
        raise ValueError("asset_recovery_calendar_unknown")
    expected = tuple(
        d.session_date for d in generators[key]().generate(start, stop - timedelta(days=1)).sessions
    )
    if sessions != expected:
        raise ValueError("asset_recovery_calendar_incomplete")
    if sessions[0] < start or sessions[-1] >= stop or price.as_of < sessions[-1]:
        raise ValueError("asset_recovery_calendar_scope_invalid")
    if set(frame.security_sid.astype(str)) != {str(status.security_sid)}:
        raise ValueError("asset_recovery_price_identity_mismatch")
    days = pd.to_datetime(frame.session_date).dt.date
    if days.isna().any() or days.duplicated().any():
        raise ValueError("asset_recovery_price_dates_invalid")
    valid = pd.Series(True, index=frame.index)
    for column in ("close_adj", "close_as_traded", "volume_provider_split_normalized"):
        values = pd.to_numeric(frame[column], errors="coerce")
        valid &= values.gt(0) & values.lt(float("inf"))
    required = {d for d in sessions if any(i.effective_from <= d < i.effective_to for i in frozen)}
    if not required or required - set(days[valid]):
        raise ValueError("asset_recovery_incomplete_valid_trading_history")
    intervals = tuple(
        replace(
            i,
            data_admitted=True,
            has_usable_market_data=True,
            is_tradable=True,
            quarantined=False,
            reason_codes=tuple(
                sorted((set(i.reason_codes) - {"research_data_quarantine"}) | {RECOVERED})
            ),
        )
        if i.quarantined
        else i
        for i in status.intervals
    )
    evidence = dict(
        policy="complete_quarantine_history_recovery_v1",
        previous_status=asdict(status),
        price_reference=asdict(price),
        calendar=calendar_evidence,
        checked_sessions=sessions,
        retrospectively_reconstructed=True,
        all_days_have_positive_trade_volume=True,
    )
    evidence = json.loads(json.dumps(evidence, default=str))
    fingerprint = sha256_hexdigest(evidence)
    source = AssetStatusReference(
        status.security_sid,
        "reviewed_quarantine_recovery_v1",
        uuid5(NAMESPACE_URL, f"asset-status-recovery:{fingerprint}"),
        fingerprint,
        max(status.knowledge_cutoff, price.knowledge_cutoff),
        intervals,
    )
    return source, evidence


def mask_recovered_quarantine(source, current):
    """Do not let an unchanged legacy carry-forward re-freeze verified past days.

    Unverified future days and any differently reasoned block are retained.
    """
    recovered = [i for i in current.intervals if RECOVERED in i.reason_codes and not i.quarantined]
    if not recovered:
        return source
    result = []
    changed = False
    for i in source.intervals:
        if not i.quarantined or set(i.reason_codes) - {
            "research_data_quarantine",
            "historical_member_exit_holding_only",
        }:
            result.append(i)
            continue
        bounds = sorted(
            {i.effective_from, i.effective_to}
            | {
                d
                for r in recovered
                for d in (r.effective_from, r.effective_to)
                if i.effective_from < d < i.effective_to
            }
        )
        for start, stop in zip(bounds, bounds[1:], strict=False):
            if any(r.effective_from <= start and stop <= r.effective_to for r in recovered):
                changed = True
            else:
                result.append(replace(i, effective_from=start, effective_to=stop))
    if not changed:
        return source
    return replace(
        source,
        source_kind="legacy_state_after_reviewed_recovery_v1",
        source_fingerprint=sha256_hexdigest(dict(original=source, remaining=tuple(result))),
        intervals=tuple(result),
    )


def recover_available_quarantines(engine, assets, pool):
    """Run after admitted prices/statuses; failed reviews remain explicit, not lifted."""
    from style_rotation.data.asset_pool import AssetPoolService
    from style_rotation.data.asset_status import AssetStatusRepository

    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("asset_recovery_requires_candidate")
    repo = AssetStatusRepository(engine)
    with engine.connect() as c:
        ids = tuple(
            c.execute(
                text(
                    "SELECT DISTINCT h.security_sid FROM data.asset_status_head h "
                    "JOIN data.asset_status_interval i "
                    "ON i.status_revision_id=h.status_revision_id "
                    "JOIN catalog.listing l ON l.security_sid=h.security_sid "
                    "WHERE i.quarantined AND l.market_key=:market"
                ),
                dict(market=pool.asset_states[0].market_key),
            ).scalars()
        )
    if not ids:
        return dict(recovered=[], pending=[])
    calendar = AssetPoolService(engine).load_dataset(
        pool, role="calendar", data_root=assets.data_root, enforce_asset_state=False
    )
    binding = pool.binding("calendar")
    result = dict(recovered=[], pending=[])
    for sid in ids:
        before = repo.reference(sid)
        frozen = [i for i in before.intervals if i.quarantined]
        if not frozen:
            continue
        start = min(i.effective_from for i in frozen)
        stop = max(i.effective_to for i in frozen)
        if stop - timedelta(days=1) > pool.coverage_end:
            result["pending"].append(dict(security_sid=str(sid), reason="calendar_not_current"))
            continue
        with engine.connect() as c:
            keys = set(
                c.execute(
                    text(
                        "SELECT DISTINCT calendar_key FROM catalog.listing WHERE security_sid=:sid"
                    ),
                    dict(sid=sid),
                ).scalars()
            )
            lifecycle = c.scalar(
                text(
                    "SELECT EXISTS(SELECT 1 FROM catalog.security_lifecycle_event "
                    "WHERE security_sid=:sid AND effective_session<:stop AND "
                    "known_at IS NOT NULL)"
                ),
                dict(sid=sid, stop=stop),
            )
        if len(keys) != 1 or lifecycle:
            result["pending"].append(
                dict(security_sid=str(sid), reason="lifecycle_or_calendar_review_required")
            )
            continue
        days = pd.to_datetime(
            calendar.loc[calendar.calendar_key.isin(keys), "session_date"]
        ).dt.date
        sessions = tuple(sorted(set(d for d in days if start <= d < stop)))
        # Coverage is pinned to an admitted calendar revision, not inferred from prices.
        if binding.coverage_start > start or binding.coverage_end < stop - timedelta(days=1):
            result["pending"].append(dict(security_sid=str(sid), reason="calendar_not_current"))
            continue
        try:
            from datetime import UTC, datetime

            price = assets.security_reference(
                sid, as_of=stop - timedelta(days=1), known_at=datetime.now(UTC)
            )
            known = max(
                [p.knowledge_cutoff_at for p in price.parts]
                + [h.knowledge_cutoff_at for p in price.parts for h in p.history]
                + [i.known_at for i in price.identities]
                + [t.known_at for t in price.listing_transitions]
                + [t.known_at for t in price.distributions]
                + [t.child_price_known_at for t in price.distributions]
            )
            price = replace(price, knowledge_cutoff=known)
            source, evidence = recovery_proposal(
                before,
                price,
                assets.read_security(price),
                sessions=sessions,
                calendar_evidence=dict(binding=asdict(binding), calendar_key=next(iter(keys))),
            )
            after = repo.publish_recovery(before, source, evidence)
            result["recovered"].append(
                dict(
                    security_sid=str(sid),
                    revision=str(after.source_revision_id),
                    previous_revision=str(before.source_revision_id),
                    sessions=len(sessions),
                )
            )
        except LookupError as error:
            if error.args != ("security_history_missing",):
                raise
            result["pending"].append(
                dict(security_sid=str(sid), reason="asset_recovery_price_missing")
            )
        except ValueError as error:
            if not str(error).startswith("asset_recovery_"):
                raise
            result["pending"].append(dict(security_sid=str(sid), reason=str(error)))
    return result
