"""Reviewed asset lifecycle evidence independent of an old pool import."""
from dataclasses import replace
from datetime import date, timedelta
from sqlalchemy import text

TERMINAL = "reviewed_cash_merger_receivable"


def current_events(connection):
    from style_rotation.data.asset_pool import AssetPoolLifecycleEvent
    rows = connection.execute(text("""SELECT e.* FROM data.reviewed_lifecycle_head h
        JOIN catalog.security_lifecycle_event e USING(lifecycle_event_id)
        JOIN data.source_snapshot s ON s.snapshot_id=h.source_snapshot_id
        WHERE s.content_hash=h.source_fingerprint ORDER BY e.security_sid,e.effective_session,e.lifecycle_event_id""")).mappings()
    return tuple(AssetPoolLifecycleEvent(**{k:r[k] for k in AssetPoolLifecycleEvent.__dataclass_fields__}) for r in rows)


def combine_events(legacy, reviewed):
    keys={(e.security_sid,e.effective_session) for e in reviewed}
    result=[e for e in legacy if (e.security_sid,e.effective_session) not in keys]
    result.extend(reviewed)
    return tuple(sorted(result,key=lambda e:(str(e.security_sid),e.effective_session,str(e.lifecycle_event_id))))


def terminal_states(states, events):
    """Trade/price state changes; membership itself is retained independently."""
    by_sid={e.security_sid:e for e in events}
    result=[]
    for state in states:
        event=by_sid.get(state.security_sid)
        if event is None or state.effective_to<=event.effective_session:
            result.append(state);continue
        start=max(state.effective_from,event.effective_session)
        if state.effective_from<start:
            result.append(replace(state,effective_to=start))
        result.append(replace(state,effective_from=start,has_usable_market_data=False,is_tradable=False,
            valuation_state="lifecycle_receivable",reason_codes=tuple(sorted(set(state.reason_codes)|{TERMINAL}))))
    return tuple(sorted(result,key=lambda s:(str(s.security_sid),s.effective_from)))


def terminal_status(source, *, stop, known):
    from style_rotation.data.asset_availability import AssetStatusInterval
    rows=[]
    for i in source.intervals:
        if i.effective_from<stop:
            rows.append(replace(i,effective_to=min(stop,i.effective_to)))
    rows.append(AssetStatusInterval(stop,date.max,True,False,False,False,known,(TERMINAL,)))
    return replace(source,knowledge_cutoff=max(source.knowledge_cutoff,known),intervals=tuple(rows))


def preserve_terminal_status(source, current):
    event=next((i for i in current.intervals if TERMINAL in i.reason_codes),None)
    if event is None:return source
    # The previously reviewed termination overrides later generic quote/catalog
    # observations; observations are still retained separately by the repository.
    return terminal_status(source,stop=event.effective_from,known=event.observed_at)


def verified_terminal_trim(connection, reference, prior, frame):
    import pandas as pd
    events=[e for e in current_events(connection) if e.security_sid==reference.security_sid]
    if len(events)!=1 or events[0].last_trading_session is None:
        return False
    stop=events[0].last_trading_session
    expected=prior.loc[pd.to_datetime(prior.session_date).dt.date.le(stop)].copy()
    if expected.empty or pd.to_datetime(frame.session_date).max().date()!=stop:
        return False
    try:
        pd.testing.assert_frame_equal(expected.sort_values('session_date').reset_index(drop=True),
            frame[expected.columns].sort_values('session_date').reset_index(drop=True),
            check_dtype=False,check_exact=True)
    except (AssertionError,KeyError):
        return False
    return True
