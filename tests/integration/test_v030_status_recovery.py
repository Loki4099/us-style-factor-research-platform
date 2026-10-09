"""Stored candidate facts; test publications are rolled back."""

import json
import os
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pandas as pd
import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.asset_status import AssetStatusRepository
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.reviewed_gaps import allowed_gap_sessions, load_reviewed_history_states
from style_rotation.data.status_recovery import RECOVERED, recover_available_quarantines
from style_rotation.data.unified import UnifiedAssetData

pytestmark = pytest.mark.integration


def engine_and_assets():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    return engine, UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")


def test_real_eqr_recovery_is_scoped_replayable_and_survives_legacy_retry(monkeypatch):
    engine, assets = engine_and_assets()
    try:
        pool = AssetPoolService(engine).resolve(
            profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
        )
        sid = UUID("e9d6af5d-8c33-5697-9d9c-57ed828c87ac")
        old_id = UUID("81fa4027-b57a-5086-ad7f-4be3209e56d3")
        with engine.connect() as c:
            txn = c.begin()
            try:

                class Sandbox:
                    url = engine.url
                    dialect = engine.dialect

                    @contextmanager
                    def connect(self):
                        yield c

                    @contextmanager
                    def begin(self):
                        with c.begin_nested():
                            yield c

                c.execute(
                    text(
                        "UPDATE data.asset_status_head SET status_revision_id=:rid "
                        "WHERE security_sid=:sid"
                    ),
                    dict(rid=old_id, sid=sid),
                )
                sandbox = Sandbox()
                repo = AssetStatusRepository(sandbox)
                old = repo.reference(sid)
                original = assets.security_reference

                def missing(candidate, **kwargs):
                    if candidate == sid:
                        raise LookupError("security_history_missing")
                    return original(candidate, **kwargs)

                with monkeypatch.context() as patch:
                    patch.setattr(assets, "security_reference", missing)
                    unavailable = recover_available_quarantines(sandbox, assets, pool)
                    assert any(
                        r["security_sid"] == str(sid)
                        and r["reason"] == "asset_recovery_price_missing"
                        for r in unavailable["pending"]
                    )
                    assert repo.reference(sid) == old
                report = recover_available_quarantines(sandbox, assets, pool)
                assert all(r["security_sid"] != str(sid) for r in report["pending"]), report
                assert any(
                    r["security_sid"] == str(sid) and r["sessions"] == 63
                    for r in report["recovered"]
                )
                new = repo.reference(sid)
                assert new.source_revision_id != old_id
                assert repo.reference(sid, revision_id=old_id) == old
                assert old.intervals[-1].quarantined
                assert not new.intervals[-1].quarantined
                assert RECOVERED in new.intervals[-1].reason_codes
                reused = repo.adopt_legacy(pool, sid, expected_head=new.source_revision_id)
                recovered_intervals = tuple(i for i in new.intervals if RECOVERED in i.reason_codes)
                assert recovered_intervals
                for restored in recovered_intervals:
                    overlap = tuple(
                        i
                        for i in reused.intervals
                        if (i.effective_to is None or i.effective_to > restored.effective_from)
                        and (
                            restored.effective_to is None
                            or i.effective_from < restored.effective_to
                        )
                    )
                    assert overlap and all(not i.quarantined for i in overlap)
                # Current legacy coverage may extend beyond the pinned old fixture.
                # Only the newly admitted quarantine tail may be recovered again.
                tail = [i for i in reused.intervals if i.quarantined]
                calendar = XNYSCalendarGenerator()
                expected_days = {
                    d.session_date
                    for i in tail
                    for d in calendar.generate(i.effective_from, i.effective_to).sessions
                    if d.session_date < i.effective_to
                }
                assert all(
                    not any(r.effective_from <= d < r.effective_to for r in recovered_intervals)
                    for d in expected_days
                )
                again = recover_available_quarantines(sandbox, assets, pool)
                actual = [r for r in again["recovered"] if r["security_sid"] == str(sid)]
                assert sum(r["sessions"] for r in actual) == len(expected_days)
                assert len(actual) == bool(expected_days)
                assert again["pending"] == report["pending"]
                final = repo.reference(sid)
                third = recover_available_quarantines(sandbox, assets, pool)
                assert third["recovered"] == []
                assert third["pending"] == again["pending"]
                assert repo.reference(sid) == final
            finally:
                txn.rollback()
    finally:
        engine.dispose()


def test_real_fisv_gap_is_exactly_the_recorded_day():
    engine, assets = engine_and_assets()
    try:
        sid = UUID("18bc22b2-9842-5649-ba65-44d835472fa4")
        pool = AssetPoolService(engine).resolve(
            profile="production_current", activation_channel="production_us_stock_sp500_current"
        )
        days = tuple(
            d.session_date
            for d in XNYSCalendarGenerator()
            .generate(pool.coverage_start, pool.coverage_end)
            .sessions
        )
        now = datetime.now(UTC)
        plan = SimpleNamespace(
            subjects=(SimpleNamespace(security_sid=sid),),
            asset_history_sessions=days,
            target_session=pool.coverage_end,
            knowledge_cutoff_at=now,
        )
        refs = load_reviewed_history_states(engine, plan)
        assert len(refs) == 1
        allowed = allowed_gap_sessions(
            refs[0], sessions=days, target_session=pool.coverage_end, known_at=now
        )
        assert allowed == {date(2025, 11, 12)}
        frame = assets.read_security(
            assets.security_reference(sid, as_of=pool.coverage_end, known_at=now)
        )
        missing = set(days) - set(pd.to_datetime(frame.session_date).dt.date)
        assert missing == allowed
    finally:
        engine.dispose()
