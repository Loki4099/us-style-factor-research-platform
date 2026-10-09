import json
import os
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

pytestmark = pytest.mark.integration


def test_reviewed_revision_preserves_history_and_requires_complete_pool_for_activation():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    reports = Path("reports/v0.30/p1")
    publication = json.loads(
        (reports / "reviewed-membership-publication-20260930.json").read_bytes()
    )
    corrections = json.loads((reports / "membership-corrections-20260930.json").read_bytes())
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    with engine.connect() as c:
        revision = (
            c.execute(
                text("SELECT * FROM data.membership_revision WHERE membership_revision_id=:id"),
                dict(id=publication["membership_revision_id"]),
            )
            .mappings()
            .one()
        )
        assert revision["coverage_end"] == date(2026, 9, 28)
        assert revision["knowledge_cutoff_at"].date() >= date(2026, 9, 30)
        assert revision["disclosure_document"]["provider_pit_claim"] is False
        assert publication["asset_pool_head_activated"] is False
        # Later publication may activate this member revision only as part of
        # the complete reviewed data release, not the membership registration.
        gates = c.execute(
            text(
                "SELECT q.disclosure_document FROM data.asset_pool_release r "
                "JOIN data.asset_pool_head h ON h.asset_pool_revision_id=r.asset_pool_revision_id "
                "JOIN data.quality_gate_assessment q USING(quality_gate_id) "
                "WHERE r.membership_revision_id=:id"
            ),
            dict(id=revision["membership_revision_id"]),
        ).scalars()
        assert all(g["historical_membership_reviewed"] for g in gates)
        for item in corrections["events"]:
            after = list(
                c.execute(
                    text(
                        "SELECT effective_from,effective_to FROM data.universe_membership_interval "
                        "WHERE membership_revision_id=:revision AND security_sid=:sid "
                        "ORDER BY effective_from"
                    ),
                    dict(
                        revision=revision["membership_revision_id"],
                        sid=item["candidate_security_sid"],
                    ),
                )
            )
            expected = [
                (date.fromisoformat(a), date.fromisoformat(b) if b else None)
                for a, b in item["after"]
            ]
            assert [tuple(r) for r in after] == expected
        # Every unchanged interval keeps its original evidence/knowledge time.
        mismatches = c.scalar(
            text("""SELECT count(*) FROM data.universe_membership_interval old
            JOIN data.universe_membership_interval new ON old.security_sid=new.security_sid
              AND old.effective_from=new.effective_from
              AND old.effective_to IS NOT DISTINCT FROM new.effective_to
            WHERE old.membership_revision_id=:old AND new.membership_revision_id=:new
              AND (old.known_at<>new.known_at
                OR old.source_fingerprint<>new.source_fingerprint)"""),
            dict(
                old=corrections["base_membership_revision"], new=revision["membership_revision_id"]
            ),
        )
        assert mismatches == 0
    engine.dispose()
