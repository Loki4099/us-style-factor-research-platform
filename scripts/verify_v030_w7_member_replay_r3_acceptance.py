"""Read-only replay of stored real official events against the canonical timeline."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.ingestion.membership import (
    MemberChange,
    SymbolEvidence,
    issuer_names_agree,
    resolve_event_identity,
)
from style_rotation.data.ingestion.membership_events import reconcile_event_tail
from style_rotation.data.membership_history import MemberInterval, pin_membership
from style_rotation.data.production import PRODUCTION_LANES


def main():
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    try:
        lane = PRODUCTION_LANES["us_stock_sp500"]
        pool = AssetPoolService(engine).resolve(
            profile="research_backtest", activation_channel=lane.research_source_channel
        )
        reference = pin_membership(engine, pool.universe_definition_id)
        with engine.connect() as c:
            monitor = c.execute(
                text(
                    "SELECT result FROM ops.pipeline_task WHERE kind='membership' AND "
                    "subject='sp500_official' AND state='completed' ORDER BY updated_at "
                    "DESC LIMIT 1"
                )
            ).scalar_one()
            identifiers = tuple(
                SymbolEvidence(
                    str(r.security_sid),
                    r.identifier_value,
                    r.identifier_type,
                    r.valid_from,
                    r.valid_to,
                )
                for r in c.execute(
                    text(
                        "SELECT "
                        "security_sid,identifier_value,identifier_type,valid_from,valid_to "
                        "FROM catalog.identifier_interval"
                    )
                )
            )
            names = dict(c.execute(text("SELECT security_sid,name FROM catalog.security")).all())
        resolved, evidence = [], []
        for article in monitor["articles"]:
            for event in article.get("events", ()):
                day = date.fromisoformat(event["effective_date"])
                if day < date(2026, 7, 1) or day > reference.coverage_end:
                    continue
                from style_rotation.data.ingestion.member_identity_review import (
                    reviewed_event_identity,
                )

                with engine.connect() as c:
                    reviewed = reviewed_event_identity(c, reference.universe_id, event)
                identity = resolve_event_identity(event["symbol"], day, identifiers)
                if reviewed is not None:
                    sid = reviewed[0]
                else:
                    if identity.status != "identifier_interval_at_event":
                        raise ValueError("event_identity_requires_review:" + event["symbol"])
                    sid = UUID(identity.security_sid)
                    if not issuer_names_agree(event["company"], names.get(sid) or ""):
                        raise ValueError("event_issuer_differs:" + event["symbol"])
                resolved.append(
                    (
                        sid,
                        MemberChange(
                            day,
                            event["action"],
                            event["symbol"],
                            event["company"],
                            date.fromisoformat(event["published_date"]),
                            event["source_url"],
                        ),
                    )
                )
                evidence.append(
                    dict(**event, security_sid=str(sid), content_hash=article["content_hash"])
                )
        if not resolved:
            raise ValueError("no_real_member_events_to_replay")
        start = min(e.effective_date for _, e in resolved) - timedelta(days=1)
        before = reference.timeline(start=reference.coverage_start, end=start)
        baseline = replace(
            reference,
            coverage_end=start,
            identities=(),
            intervals=tuple(
                MemberInterval(
                    i.security_sid,
                    i.effective_from,
                    None if i.effective_to == start + timedelta(days=1) else i.effective_to,
                )
                for i in before
            ),
        )
        rows = reconcile_event_tail(
            baseline, reference.coverage_end, reference.members(reference.coverage_end), resolved
        )
        actual = replace(reference, intervals=rows, identities=()).timeline(
            start=reference.coverage_start, end=reference.coverage_end
        )
        expected = reference.timeline(start=reference.coverage_start, end=reference.coverage_end)
        if actual != expected:
            raise ValueError("real_event_replay_differs_from_canonical_history")
        report = dict(
            checked_at=datetime.now(UTC).isoformat(),
            status="passed",
            database_mutated=False,
            canonical_revision=str(reference.membership_revision_id),
            baseline_through=str(start),
            through=str(reference.coverage_end),
            events=evidence,
            intervals=len(actual),
            full_timeline_matches=True,
        )
        Path("reports/v0.30/p1/round3-acceptance/member-event-replay.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(
            json.dumps({k: v for k, v in report.items() if k != "events"}), "events", len(evidence)
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
