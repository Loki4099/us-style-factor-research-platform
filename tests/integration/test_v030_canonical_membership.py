"""Canonical member head and consumer replay checks against the candidate database."""

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.ingestion.membership_head import (
    reconcile_membership_consumers,
    membership_consumers_current,
    verified_member_through,
)
from style_rotation.data.membership_history import pin_membership
from style_rotation.data.production import PRODUCTION_LANES

pytestmark = pytest.mark.integration


def test_canonical_head_and_historical_consumer_are_same_and_replay_is_noop():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    e = create_engine(json.loads(Path("deployment/v030-runtime.json").read_bytes())["database_url"])
    assert e.url.database == "style_rotation_v030_candidate"
    try:
        pools = AssetPoolService(e)
        lane = PRODUCTION_LANES["us_stock_sp500"]
        old = pools.resolve(
            profile="research_backtest", activation_channel=lane.research_source_channel
        )
        member = pin_membership(e, old.universe_definition_id)
        assert old.membership_revision_id == member.membership_revision_id
        with e.connect() as c:
            before = c.scalar(text("SELECT count(*) FROM data.asset_pool_release"))
        if verified_member_through(e, member) < old.coverage_end:
            # A read-only check must not silently repair an unverified head.
            assert not membership_consumers_current(e, pools, lane, old.coverage_end)
            return
        result = reconcile_membership_consumers(e, pools, lane, old.coverage_end)
        assert result["head"]["advanced_sessions"] == []
        assert result["consumer"]["status"] == "already_current"
        with e.connect() as c:
            assert c.scalar(text("SELECT count(*) FROM data.asset_pool_release")) == before
            disclosure = c.scalar(
                text(
                    "SELECT disclosure_document FROM data.quality_gate_assessment "
                    "WHERE quality_gate_id=:id"
                ),
                dict(id=old.quality_gate_id),
            )
        # Reference-only releases preserve the earlier immutable membership disclosure.
        visited = {str(old.asset_pool_revision_id)}
        while "membership_rebase" not in disclosure:
            predecessor = disclosure.get("predecessor_pool")
            assert predecessor and predecessor not in visited
            visited.add(predecessor)
            with e.connect() as c:
                row = c.execute(text("""SELECT p.membership_revision_id,q.disclosure_document
                    FROM data.asset_pool_release p
                    JOIN data.quality_gate_assessment q USING(quality_gate_id)
                    WHERE p.asset_pool_revision_id=:id"""), {"id": predecessor}).mappings().one()
            assert row["membership_revision_id"] == old.membership_revision_id
            disclosure = row["disclosure_document"]
        unavailable = set(disclosure["membership_rebase"]["members_without_admitted_state"])
        assert unavailable <= set(map(str, member.members(old.coverage_end)))
        assert unavailable.isdisjoint(map(str, old.available_security_sids))
        assert all(
            not s.is_tradable for s in old.asset_states if str(s.security_sid) in unavailable
        )
    finally:
        e.dispose()


def test_event_tail_publication_schema_and_idempotence_are_transactional(monkeypatch):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate database test disabled")
    from contextlib import nullcontext
    from dataclasses import replace
    from datetime import timedelta
    from types import SimpleNamespace
    from style_rotation.data.ingestion.membership_events import publish_event_extension
    from style_rotation.data.ingestion import membership_monitor

    e = create_engine(json.loads(Path("deployment/v030-runtime.json").read_bytes())["database_url"])
    assert e.url.database == "style_rotation_v030_candidate"
    try:
        pools = AssetPoolService(e)
        lane = PRODUCTION_LANES["us_stock_sp500"]
        production = pools.resolve(
            profile="production_current", activation_channel=lane.activation_channel
        )
        history = pools.resolve(
            profile="research_backtest", activation_channel=lane.research_source_channel
        )
        member = pin_membership(e, history.universe_definition_id)
        prior = replace(member, coverage_end=member.coverage_end - timedelta(days=1))
        # Controlled no-change fixture tests persistence, not real archive completeness.
        with e.connect() as c:
            tx = c.begin()
            try:
                raw = (
                    c.execute(
                        text("SELECT snapshot_id,content_hash FROM data.source_snapshot LIMIT 1")
                    )
                    .mappings()
                    .one()
                )
                archive = dict(
                    snapshot_id=str(raw["snapshot_id"]), content_hash=raw["content_hash"]
                )
                monkeypatch.setattr(
                    membership_monitor,
                    "scan_membership",
                    lambda *a, **k: dict(
                        archive_reaches_window_start=True,
                        review_required=0,
                        articles=[],
                        archive=archive,
                    ),
                )
                engine = SimpleNamespace(
                    connect=lambda: nullcontext(c), begin=lambda: nullcontext(c)
                )
                before = c.scalar(text("SELECT count(*) FROM data.membership_revision"))
                result = publish_event_extension(
                    engine, prior, production, member.members(member.coverage_end)
                )
                repeated = publish_event_extension(
                    engine, prior, production, member.members(member.coverage_end)
                )
                assert result == repeated
                # Member ancestry retains legacy events unchanged. Asset-level
                # reviewed actions are independent of a member revision.
                assert (
                    AssetPoolService._lifecycle_events(
                        c, membership_revision_id=result.membership_revision_id
                    )
                    == AssetPoolService._lifecycle_events(c, membership_revision_id=member.membership_revision_id)
                )
                from style_rotation.data.reviewed_lifecycle import current_events
                reviewed = current_events(c)
                by_id = {event.lifecycle_event_id: event for event in history.lifecycle_events}
                assert reviewed and all(by_id.get(event.lifecycle_event_id) == event for event in reviewed)
                assert c.scalar(text("SELECT count(*) FROM data.membership_revision")) == before + 1
                assert (
                    c.scalar(
                        text(
                            "SELECT coverage_end FROM data.membership_revision WHERE membership_revision_id=:r"
                        ),
                        dict(r=result.membership_revision_id),
                    )
                    == production.coverage_end
                )
                assert (
                    c.scalar(
                        text(
                            "SELECT membership_revision_id FROM data.universe_membership_head WHERE universe_definition_id=:u"
                        ),
                        dict(u=member.universe_id),
                    )
                    == member.membership_revision_id
                )
            finally:
                tx.rollback()
    finally:
        e.dispose()
