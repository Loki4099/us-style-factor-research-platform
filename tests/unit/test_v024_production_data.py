from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import pytest

from scripts.import_v024_qualified_asset_metadata import _provider_symbol_hint_rows
from style_rotation.data.production import (
    ProductionRefreshPlan,
    ProductionRefreshSubject,
    assess_production_market_revision,
    build_production_refresh_plan,
    latest_safe_completed_session,
    resolve_v024_production_history_requirement,
)
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.revision.contracts import publish_market_daily_revision


def _subject(*, venue_mic: str = "ARCX") -> ProductionRefreshSubject:
    return ProductionRefreshSubject(
        security_sid=uuid.uuid5(uuid.NAMESPACE_URL, "v024-production-security"),
        listing_sid=uuid.uuid5(uuid.NAMESPACE_URL, "v024-production-listing"),
        provider_symbol="SPY",
        venue_mic=venue_mic,
        currency="USD",
        calendar_key="XNYS",
        listing_valid_from=date(1993, 1, 29),
        required_history_sessions=3,
    )


def _plan(subject: ProductionRefreshSubject | None = None):
    return build_production_refresh_plan(
        lane="us_etf_exact20",
        universe_definition_id=uuid.uuid4(),
        membership_revision_id=uuid.uuid4(),
        target_session=date(2026, 9, 2),
        calendar_sessions=tuple(
            item.date() for item in pd.bdate_range("2026-08-17", "2026-09-02")
        ),
        subjects=(subject or _subject(),),
        provider_contract_fingerprint="a" * 64,
        cleaning_fingerprint="b" * 64,
        calendar_revision_fingerprint="c" * 64,
        parent_market_revision_fingerprint=None,
        expected_head_generation=None,
        knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
    )


def _canonical(subject: ProductionRefreshSubject) -> pd.DataFrame:
    sessions = pd.to_datetime(["2026-08-31", "2026-09-01", "2026-09-02"])
    frame = pd.DataFrame(
        {
            "listing_sid": [str(subject.listing_sid)] * 3,
            "session_date": sessions,
            "security_sid": [str(subject.security_sid)] * 3,
            "currency": ["USD"] * 3,
            "open_provider_split_normalized": [100.0, 101.0, 102.0],
            "high_provider_split_normalized": [102.0, 103.0, 104.0],
            "low_provider_split_normalized": [99.0, 100.0, 101.0],
            "close_provider_split_normalized": [101.0, 102.0, 103.0],
            "close_as_traded": [101.0, 102.0, 103.0],
            "volume_provider_split_normalized": [10.0, 11.0, 12.0],
            "cash_dividend": [0.0, 0.0, 0.0],
            "capital_gain_distribution": [0.0, 0.0, 0.0],
            "split_ratio": [1.0, 1.0, 1.0],
            "source_as_of_at": [datetime(2026, 9, 3, tzinfo=UTC)] * 3,
            "source_row_fingerprint": ["d" * 64] * 3,
        }
    ).set_index(["listing_sid", "session_date"])
    return build_total_return_panel(frame)


def test_production_plan_and_quality_pass_only_complete_current_history(tmp_path: Path) -> None:
    plan = _plan()
    assert plan.required_sessions == (
        date(2026, 8, 31),
        date(2026, 9, 1),
        date(2026, 9, 2),
    )
    assert plan.coordinate_buffer_sessions == tuple(
        item.date() for item in pd.bdate_range("2026-08-17", "2026-08-28")
    )
    assert plan.acquisition_start == date(2026, 8, 17)
    frame = _canonical(plan.subjects[0])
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

    report = assess_production_market_revision(
        plan=plan,
        manifest=manifest,
        frame=frame.reset_index(),
    )

    assert report.status == "passed"
    assert report.blocker_count == 0
    assert report.eligibility[0].freshness_state == "fresh"

    missing_tail = frame.reset_index().iloc[:-1]
    blocked = assess_production_market_revision(
        plan=plan,
        manifest=manifest,
        frame=missing_tail,
    )
    assert blocked.status == "blocked"
    assert "latest_completed_session_missing" in blocked.eligibility[0].reason_codes


def test_production_plan_rejects_ambiguous_lane_and_unresolved_venue(tmp_path: Path) -> None:
    invalid = _plan().model_dump(mode="python")
    invalid["activation_channel"] = "production_default"
    with pytest.raises(ValueError, match="lane identity"):
        ProductionRefreshPlan.model_validate(invalid)

    plan = _plan(_subject(venue_mic="UNRESOLVED"))
    frame = _canonical(plan.subjects[0])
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
    report = assess_production_market_revision(
        plan=plan,
        manifest=manifest,
        frame=frame.reset_index(),
    )
    assert report.status == "blocked"
    assert report.eligibility[0].reason_codes == ("current_venue_unresolved",)


def test_history_requirement_and_safe_close_are_contract_derived() -> None:
    assert (
        resolve_v024_production_history_requirement(
            Path("v0.24/registries/factors.v0.24.0.json")
        )
        == 1262
    )
    closes = (
        (date(2026, 7, 2), datetime(2026, 7, 2, 17, tzinfo=UTC)),
        (date(2026, 7, 6), datetime(2026, 7, 6, 20, tzinfo=UTC)),
    )
    assert (
        latest_safe_completed_session(
            session_closes=closes,
            now=datetime(2026, 7, 2, 20, tzinfo=UTC),
            safe_delay_minutes=150,
        )
        == date(2026, 7, 2)
    )


def test_reviewed_provider_symbol_is_only_an_acquisition_hint() -> None:
    subject = _subject()
    identities = pd.DataFrame(
        [
            {
                "security_sid": str(subject.security_sid),
                "listing_sid": str(subject.listing_sid),
                "provider_symbol": "SPY",
            }
        ]
    )
    evidence = pd.DataFrame(
        [
            {
                "security_sid": str(subject.security_sid),
                "provider_scope": "yahoo_yfinance",
                "identifier_type": "provider_symbol",
                "identifier_value": "SPY",
            }
        ]
    )
    rows = _provider_symbol_hint_rows(
        identities,
        evidence,
        {str(subject.listing_sid): (date(1993, 1, 29), date(2026, 8, 27))},
        evidence_object_hash="a" * 64,
    )
    assert rows[0]["identifier_type"] == "acquisition_symbol_hint"
    assert rows[0]["valid_from"] is None
    assert rows[0]["valid_to"] is None
