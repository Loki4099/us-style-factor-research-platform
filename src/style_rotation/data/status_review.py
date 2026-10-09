"""Read-only missing-status review. Evidence discovery never grants trading permission."""

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.universe_identity import DATED_MEMBERSHIP_MODES, membership_universe


def status_gap_reason(row):
    if not row["has_listing"]:
        return "listing_identity_review_required"
    if row["legacy_state_rows"]:
        return "legacy_state_gate_and_conflict_review_required"
    if row["has_lifecycle_evidence"]:
        return "lifecycle_does_not_establish_full_trading_history"
    if row["has_direct_price_head"]:
        return "price_without_independent_trading_evidence"
    return "status_and_price_evidence_missing"


def review_member_status(engine, assets, pool, *, detailed=True):
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("status_review_requires_candidate")
    reference = None
    if pool.membership_mode in DATED_MEMBERSHIP_MODES:
        reference = assets.membership_reference(membership_universe(assets, pool))
        ids = tuple(
            sorted(
                {
                    i.security_sid
                    for i in reference.timeline(
                        start=reference.coverage_start, end=reference.coverage_end
                    )
                },
                key=str,
            )
        )
    else:
        ids = tuple(sorted({s.security_sid for s in pool.asset_states}, key=str))
    legacy_sql = "0"
    lifecycle_sql = "false"
    if detailed:
        legacy_sql = """(SELECT count(*) FROM data.research_asset_state_interval r
                WHERE r.security_sid=requested.sid)
              + (SELECT count(*) FROM data.production_eligibility_snapshot p
                WHERE p.security_sid=requested.sid)"""
        lifecycle_sql = """EXISTS(SELECT 1 FROM catalog.security_lifecycle_event e
                WHERE e.security_sid=requested.sid)"""
    # One snapshot for all status/listing/evidence inventory checks. A price head,
    # active master flag or pool membership is not independent trading evidence.
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
        c.execute(text("SET TRANSACTION READ ONLY"))
        rows = (
            c.execute(
                text(f"""
            SELECT requested.sid AS security_sid,s.security_key,
              EXISTS(SELECT 1 FROM catalog.listing l
                WHERE l.security_sid=requested.sid) has_listing,
              EXISTS(SELECT 1 FROM catalog.listing l JOIN data.asset_dimension_head h
                USING(listing_sid)
                WHERE l.security_sid=requested.sid AND h.dimension_key='market_daily_bar')
                has_direct_price_head,
              {legacy_sql} AS legacy_state_rows,
              {lifecycle_sql} has_lifecycle_evidence
            FROM unnest(CAST(:ids AS uuid[])) requested(sid)
            LEFT JOIN catalog.security s ON s.security_sid=requested.sid
            WHERE NOT EXISTS(SELECT 1 FROM data.asset_status_head h
                WHERE h.security_sid=requested.sid)
            ORDER BY requested.sid
        """),
                dict(ids=list(ids)),
            )
            .mappings()
            .all()
        )
    gaps = [dict(**dict(r), reason=status_gap_reason(r)) for r in rows]
    summary = dict(
        selected_identities=len(ids),
        missing_status_identities=len(gaps),
        priced_without_status=sum(r["has_direct_price_head"] for r in gaps),
        missing_listing_and_status=sum(not r["has_listing"] for r in gaps),
        legacy_state_evidence_candidates=sum(bool(r["legacy_state_rows"]) for r in gaps),
    )
    if not detailed:
        summary.pop("legacy_state_evidence_candidates")
    result = dict(
        policy="missing_status_evidence_inventory_v1" if detailed else "missing_status_summary_v1",
        selection_fingerprint=sha256_hexdigest(ids),
        summary=summary,
        membership_reference_fingerprint=reference.fingerprint if reference else None,
        membership_start=reference.coverage_start if reference else None,
        membership_end=reference.coverage_end if reference else None,
        gaps=gaps if detailed else [],
        inventory_only=True,
        detailed_inventory=detailed,
        trading_permission_inferred=False,
    )
    result["fingerprint"] = sha256_hexdigest(result)
    return result
