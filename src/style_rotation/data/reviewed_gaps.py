"""Dated, already recorded historical gaps never waive current freshness checks."""

import json

from sqlalchemy import text

from style_rotation.data.asset_status import AssetStatusRepository


def allowed_gap_sessions(reference, *, sessions, target_session, known_at):
    if reference.knowledge_cutoff > known_at:
        raise ValueError("reviewed_gap_evidence_newer_than_plan")
    return frozenset(
        day
        for day in sessions
        if day < target_session
        and any(
            i.effective_from <= day < i.effective_to
            and not i.data_admitted
            and not i.has_usable_market_data
            and not i.is_tradable
            and not i.quarantined
            and i.reason_codes == ("temporary_missing_market_bar",)
            for i in reference.intervals
        )
    )


def load_reviewed_history_states(engine, plan):
    if engine.url.database != "style_rotation_v030_candidate":
        return ()
    # Only inspect assets with a recorded temporary gap. Do not load all heads
    # for every normal refresh, and do not infer a gap from missing provider rows.
    with engine.connect() as c:
        candidates = set(
            c.execute(
                text(
                    "SELECT DISTINCT r.security_sid "
                    "FROM data.asset_status_revision r JOIN data.asset_status_interval i "
                    "USING(status_revision_id) WHERE i.reason_codes @> CAST(:reasons AS jsonb)"
                ),
                dict(reasons=json.dumps(["temporary_missing_market_bar"])),
            ).scalars()
        )
    wanted = candidates & {s.security_sid for s in plan.subjects}
    repo = AssetStatusRepository(engine)
    result = []
    for sid in sorted(wanted, key=str):
        ref = repo.reference(sid)
        if allowed_gap_sessions(
            ref,
            sessions=plan.asset_history_sessions,
            target_session=plan.target_session,
            known_at=plan.knowledge_cutoff_at,
        ):
            result.append(ref)
    return tuple(result)
