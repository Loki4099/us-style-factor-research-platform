"""Read-only audit of the one canonical member timeline and active consumer references."""

import json
from dataclasses import asdict
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.ingestion.member_repair import canonical_security
from style_rotation.data.membership_history import pin_membership
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.runtime.freshness import membership_alignment


def main():
    root = Path(__file__).resolve().parents[1]
    config = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(config["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_required")
    try:
        pools = AssetPoolService(engine)
        lane = PRODUCTION_LANES["us_stock_sp500"]
        history = pools.resolve(
            profile="research_backtest", activation_channel=lane.research_source_channel
        )
        production = pools.resolve(
            profile="production_current", activation_channel=lane.activation_channel
        )
        member = pin_membership(engine, history.universe_definition_id)
        from style_rotation.data.ingestion.membership_head import verified_member_through

        verified = verified_member_through(engine, member)
        timeline = member.timeline(start=member.coverage_start, end=member.coverage_end)
        observed = pin_membership(
            engine, production.universe_definition_id, revision_id=production.membership_revision_id
        )
        day = min(member.coverage_end, observed.coverage_end)
        normalized_observation = {
            UUID(
                canonical_security(
                    sid,
                    day,
                    [asdict(i) for i in member.identities],
                    known_at=member.knowledge_cutoff_at,
                )
            )
            for sid in observed.members(day)
        }
        production_match = set(member.members(day)) == normalized_observation
        with engine.connect() as c:
            disclosure = c.scalar(
                text(
                    "SELECT disclosure_document FROM data.quality_gate_assessment "
                    "WHERE quality_gate_id=:id"
                ),
                dict(id=history.quality_gate_id),
            )
            state = (
                c.execute(
                    text(
                        "SELECT membership_revision_id,generation "
                        "FROM data.universe_membership_head "
                        "WHERE universe_definition_id=:id"
                    ),
                    dict(id=member.universe_id),
                )
                .mappings()
                .one()
            )
        report = dict(
            checked_at=datetime.now(UTC),
            membership_revision=str(member.membership_revision_id),
            verified_member_through=verified,
            coverage_verified=verified >= member.coverage_end,
            observation_through=observed.coverage_end,
            coverage_start=member.coverage_start,
            coverage_end=member.coverage_end,
            securities=len({m.security_sid for m in timeline}),
            intervals=len(timeline),
            head_generation=state["generation"],
            history_same_revision=history.membership_revision_id == member.membership_revision_id,
            production_observation_matches=production_match,
            production_compared_session=day,
            active_members=len(member.members(member.coverage_end)),
            alignment=membership_alignment(engine, history),
            year_end_counts={
                str(y): len(member.members(date(y, 12, 31)))
                for y in range(member.coverage_start.year, member.coverage_end.year)
                if date(y, 12, 31) >= member.coverage_start
            },
            availability=disclosure.get("membership_rebase"),
            full_history_independently_certified=False,
            caveat=(
                "Single canonical timeline and structural validity do not certify "
                "every original historical source event."
            ),
        )
        output = root / "reports/v0.30/p1/canonical-membership-current.json"
        output.write_text(
            json.dumps(report, default=str, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    k: report[k]
                    for k in [
                        "membership_revision",
                        "coverage_end",
                        "active_members",
                        "history_same_revision",
                        "production_observation_matches",
                        "full_history_independently_certified",
                    ]
                },
                default=str,
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
