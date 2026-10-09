"""Publish retained dated ETF membership; never derive members in a consumer."""

import json
from datetime import timedelta
from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest


def clipped_members(rows, start, end):
    stop = end + timedelta(days=1)
    result = []
    for row in rows:
        left = max(start, row["effective_from"])
        right = min(stop, row["effective_to"] or stop)
        if left < right:
            result.append((str(row["security_sid"]), left, right))
    result.sort()
    if not result:
        raise ValueError("fixed_membership_empty_overlap")
    for a, b in zip(result, result[1:], strict=False):
        if a[0] == b[0] and a[2] > b[1]:
            raise ValueError("fixed_membership_overlapping_intervals")
    return tuple(result)


def require_matching_members(left, right, start, end):
    if start > end or clipped_members(left, start, end) != clipped_members(right, start, end):
        raise ValueError("fixed_membership_conflict_requires_dated_review")


def fixed_membership_current(engine, pool):
    if pool.membership_mode != "fixed_research_selection":
        return True
    with engine.connect() as c:
        revision = c.scalar(
            text(
                "SELECT membership_revision_id FROM data.universe_membership_head "
                "WHERE universe_definition_id=:u"
            ),
            dict(u=pool.universe_definition_id),
        )
    return revision == pool.membership_revision_id


def publish_fixed_membership_head(engine, lane):
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("fixed_membership_requires_candidate")
    with engine.begin() as c:
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            dict(key="fixed-membership:" + lane.research_source_channel),
        )

        def pool(profile, channel):
            return (
                c.execute(
                    text("""SELECT p.universe_definition_id,p.membership_revision_id,
                u.membership_mode,m.coverage_start,m.coverage_end,m.disclosure_document
                FROM data.asset_pool_head h
                JOIN data.asset_pool_release p USING(asset_pool_revision_id)
                JOIN catalog.universe_definition u USING(universe_definition_id)
                JOIN data.membership_revision m USING(membership_revision_id)
                WHERE h.usage_profile=:profile AND h.activation_channel=:channel
                FOR SHARE OF h"""),
                    dict(profile=profile, channel=channel),
                )
                .mappings()
                .one()
            )

        history = pool("research_backtest", lane.research_source_channel)
        if history["membership_mode"] != "fixed_research_selection":
            return {"status": "not_fixed_selection"}
        recent = pool("production_current", lane.activation_channel)
        if recent["universe_definition_id"] != history["universe_definition_id"]:
            raise ValueError("fixed_membership_universe_differs")
        for source in (history, recent):
            if (
                source["disclosure_document"].get("membership_start")
                != "first_supported_market_session_per_security"
            ):
                raise ValueError("fixed_membership_methodology_requires_review")

        def members(revision):
            return (
                c.execute(
                    text(
                        "SELECT security_sid,effective_from,effective_to "
                        "FROM data.universe_membership_interval WHERE membership_revision_id=:r"
                    ),
                    dict(r=revision),
                )
                .mappings()
                .all()
            )

        rows = members(history["membership_revision_id"])
        start = max(history["coverage_start"], recent["coverage_start"])
        end = min(history["coverage_end"], recent["coverage_end"])
        require_matching_members(rows, members(recent["membership_revision_id"]), start, end)
        current = (
            c.execute(
                text(
                    "SELECT membership_revision_id,generation "
                    "FROM data.universe_membership_head WHERE universe_definition_id=:u FOR UPDATE"
                ),
                dict(u=history["universe_definition_id"]),
            )
            .mappings()
            .first()
        )
        if current and current["membership_revision_id"] == history["membership_revision_id"]:
            return {"status": "unchanged", "revision": str(current["membership_revision_id"])}
        if current:
            old = (
                c.execute(
                    text(
                        "SELECT coverage_start,coverage_end FROM data.membership_revision "
                        "WHERE membership_revision_id=:r"
                    ),
                    dict(r=current["membership_revision_id"]),
                )
                .mappings()
                .one()
            )
            if (
                history["coverage_start"] != old["coverage_start"]
                or history["coverage_end"] < old["coverage_end"]
            ):
                raise ValueError("fixed_membership_history_regression")
            # Automatic extension retains the exact selection and dates. New members
            # or corrections require explicit reviewed publication, not inference.
            previous = members(current["membership_revision_id"])

            def signature(rr):
                return sorted(
                    (str(x["security_sid"]), x["effective_from"], str(x["effective_to"]))
                    for x in rr
                )

            if signature(rows) != signature(previous):
                raise ValueError("fixed_membership_change_requires_dated_review")
        evidence = dict(
            policy="dated_fixed_etf_membership_v1",
            provider_pit_claim=False,
            history_source=str(history["membership_revision_id"]),
            current_source=str(recent["membership_revision_id"]),
            full_history_certified=False,
            differences=[],
        )
        check = uuid5(
            NAMESPACE_URL,
            "fixed-membership:"
            + sha256_hexdigest(
                dict(
                    left=history["membership_revision_id"],
                    right=recent["membership_revision_id"],
                    start=start,
                    end=end,
                )
            ),
        )
        c.execute(
            text("""INSERT INTO data.membership_reconciliation
            (reconciliation_id,left_revision_id,right_revision_id,coverage_start,coverage_end,result,evidence)
            VALUES(:id,:left,:right,:start,:end,'matched',CAST(:evidence AS jsonb))
            ON CONFLICT DO NOTHING"""),
            dict(
                id=check,
                left=history["membership_revision_id"],
                right=recent["membership_revision_id"],
                start=start,
                end=end,
                evidence=json.dumps(evidence),
            ),
        )
        c.execute(
            text("""INSERT INTO data.universe_membership_head
            (universe_definition_id,membership_revision_id,reconciliation_id,generation)
            VALUES(:u,:r,:check,1) ON CONFLICT (universe_definition_id) DO UPDATE
            SET membership_revision_id=EXCLUDED.membership_revision_id,
                reconciliation_id=EXCLUDED.reconciliation_id,
                generation=data.universe_membership_head.generation+1,updated_at=now()"""),
            dict(
                u=history["universe_definition_id"],
                r=history["membership_revision_id"],
                check=check,
            ),
        )
        return dict(
            status="published",
            revision=str(history["membership_revision_id"]),
            coverage_start=str(history["coverage_start"]),
            coverage_end=str(history["coverage_end"]),
        )
