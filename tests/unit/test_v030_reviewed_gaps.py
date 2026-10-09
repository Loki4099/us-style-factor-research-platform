from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from scripts.refresh_v024_production_asset_pool import _market_assessment
from style_rotation.data.asset_availability import AssetStatusInterval, AssetStatusReference
from style_rotation.data.production import assess_production_market_revision
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.reviewed_gaps import allowed_gap_sessions, load_reviewed_history_states
from style_rotation.data.revision.contracts import publish_market_daily_revision
from tests.unit.test_v024_production_data import _canonical, _plan


def evidence(plan, day=None):
    day = day or plan.asset_history_sessions[1]
    return AssetStatusReference(
        plan.subjects[0].security_sid,
        "asset_status_revision_v1",
        UUID(int=3),
        "a" * 64,
        plan.knowledge_cutoff_at,
        (
            AssetStatusInterval(
                day,
                day + timedelta(days=1),
                False,
                False,
                False,
                False,
                None,
                ("temporary_missing_market_bar",),
            ),
        ),
    )


def assess(tmp_path):
    plan = _plan()
    frame = build_total_return_panel(_canonical(plan.subjects[0]).iloc[[0, 2]])
    manifest = publish_market_daily_revision(
        object_root=tmp_path / "objects",
        manifest_root=tmp_path / "manifests",
        dataset_key="market_daily_bar",
        frame=frame,
        generation_fingerprint=plan.fingerprint,
        schema_fingerprint="e" * 64,
        cleaning_version_fingerprint=plan.cleaning_fingerprint,
        source_identity_by_subject={str(plan.subjects[0].listing_sid): ("f" * 64,)},
    )
    return plan, manifest, frame.reset_index()


def test_reviewed_gap_unblocks_current_quote_without_synthesizing_history(tmp_path):
    plan, manifest, frame = assess(tmp_path)
    old = assess_production_market_revision(plan=plan, manifest=manifest, frame=frame)
    new = assess_production_market_revision(
        plan=plan, manifest=manifest, frame=frame, reviewed_history_states=(evidence(plan),)
    )
    assert old.eligibility[0].is_tradable is False
    assert new.status == "passed" and new.eligibility[0].is_tradable, new.findings
    assert len(frame) == 2
    warning = next(f for f in new.findings if f.reason_code == "reviewed_historical_price_gap")
    assert warning.details["missing_sessions"] == (plan.asset_history_sessions[1],)
    assert warning.details["historical_rows_filled"] is False
    a = _market_assessment(
        UUID(int=4), quality_report=old, plan=plan, assessed_at=plan.knowledge_cutoff_at
    )
    b = _market_assessment(
        UUID(int=4), quality_report=new, plan=plan, assessed_at=plan.knowledge_cutoff_at
    )
    assert a.quality_assessment_id != b.quality_assessment_id
    assert a.policy_key == "daily_ohlcv_production_current_v0.24"
    assert b.policy_key == "daily_ohlcv_reviewed_history_gaps_v030"


def test_latest_unknown_quarantined_and_future_gaps_do_not_get_waivers(tmp_path):
    plan, manifest, frame = assess(tmp_path)
    ref = evidence(plan)
    for invalid in (
        evidence(plan, plan.target_session),
        replace(ref, intervals=(replace(ref.intervals[0], quarantined=True),)),
        replace(ref, intervals=(replace(ref.intervals[0], reason_codes=("unknown",)),)),
    ):
        report = assess_production_market_revision(
            plan=plan, manifest=manifest, frame=frame, reviewed_history_states=(invalid,)
        )
        assert not report.eligibility[0].is_tradable
    with pytest.raises(ValueError, match="newer_than"):
        allowed_gap_sessions(
            replace(ref, knowledge_cutoff=ref.knowledge_cutoff + timedelta(days=1)),
            sessions=plan.asset_history_sessions,
            target_session=plan.target_session,
            known_at=plan.knowledge_cutoff_at,
        )
    current_missing = frame.iloc[:1]
    report = assess_production_market_revision(
        plan=plan, manifest=manifest, frame=current_missing, reviewed_history_states=(ref,)
    )
    assert "latest_completed_session_missing" in report.eligibility[0].reason_codes
    assert not report.eligibility[0].is_tradable


def test_scope_and_formal_database_are_not_relaxed(tmp_path):
    plan, manifest, frame = assess(tmp_path)
    with pytest.raises(ValueError, match="scope_invalid"):
        assess_production_market_revision(
            plan=plan,
            manifest=manifest,
            frame=frame,
            reviewed_history_states=(replace(evidence(plan), security_sid=UUID(int=987)),),
        )
    assert (
        load_reviewed_history_states(SimpleNamespace(url=SimpleNamespace(database="formal")), plan)
        == ()
    )
