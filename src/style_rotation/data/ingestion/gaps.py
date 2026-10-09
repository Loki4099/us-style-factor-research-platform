"""Durable research gap visibility across membership revisions of one universe."""

from typing import Any

from sqlalchemy import text


def research_gaps(
    connection: Any, universe: Any = None, start: Any = None, end: Any = None
) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in connection.execute(
            text("""
        SELECT m.universe_definition_id, g.subject_key, g.source_key, g.reason_code,
               g.status, max(g.resolution_evidence->>'symbol') AS symbol,
               min(g.session_date) AS first_session, max(g.session_date) AS last_session,
               count(DISTINCT g.session_date) AS missing_sessions
        FROM ops.collection_gap g
        JOIN data.membership_revision m ON m.artifact_id=g.scope_artifact_id
        WHERE g.usage_profile='research_backtest'
          AND g.status IN ('open','retry_wait','blocked')
          AND (CAST(:universe AS uuid) IS NULL OR m.universe_definition_id=:universe)
          AND (CAST(:start AS date) IS NULL OR g.session_date>=:start)
          AND (CAST(:end AS date) IS NULL OR g.session_date<=:end)
        GROUP BY m.universe_definition_id,g.subject_key,g.source_key,g.reason_code,g.status
        ORDER BY g.subject_key,g.source_key,g.reason_code,g.status
    """),
            dict(universe=universe, start=start, end=end),
        ).mappings()
    ]


def assert_research_gap_free(connection: Any, universe: Any, start: Any, end: Any) -> None:
    gaps = research_gaps(connection, universe, start, end)
    if gaps:
        count = sum(row["missing_sessions"] for row in gaps)
        raise ValueError(f"research_unresolved_member_price_gaps:{count}")


def assess_release_gaps(connection, universe, start, end, states):
    """Assess actual release states, retaining unresolved source gaps in the ledger."""
    rows = connection.execute(
        text("""
        SELECT DISTINCT g.subject_key,g.session_date FROM ops.collection_gap g
        JOIN data.membership_revision m ON m.artifact_id=g.scope_artifact_id
        WHERE m.universe_definition_id=:universe
          AND g.usage_profile='research_backtest'
          AND g.status IN ('open','retry_wait','blocked')
          AND g.session_date BETWEEN :start AND :end
        ORDER BY g.subject_key,g.session_date
    """),
        dict(universe=universe, start=start, end=end),
    ).mappings()
    return classify_release_gaps(rows, states)


def classify_release_gaps(rows, states):
    by_security = {}
    for state in states:
        by_security.setdefault(str(state.security_sid), []).append(state)
    result = {"blocked": [], "quarantined": [], "outside_release_scope": []}
    for row in rows:
        security, day = row["subject_key"], row["session_date"]
        history = by_security.get(security, ())
        active = [
            s
            for s in history
            if (s.effective_from is None or s.effective_from <= day)
            and (s.effective_to is None or day < s.effective_to)
        ]
        if len(active) > 1:
            raise ValueError("research_gap_state_intervals_overlap")
        if not history:
            status = "outside_release_scope"
        elif (
            active
            and not active[0].is_tradable
            and not active[0].has_usable_market_data
            and "research_data_quarantine" in active[0].reason_codes
            and active[0].valuation_state == "research_quarantine_carry_last_legal_close"
        ):
            status = "quarantined"
        else:
            # A removed member may still be held. Absence of an active state
            # is not evidence that the missing valuation can be ignored.
            status = "blocked"
        result[status].append(dict(security_sid=security, session_date=str(day)))
    return result
