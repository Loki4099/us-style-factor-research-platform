from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, date, datetime

import httpx
import pandas as pd
import pytest

from scripts.publish_v024_cn_etf_research_baseline import _restore_raw_from_hfq_candidate
from style_rotation.data.production import (
    PRODUCTION_LANES,
    ProductionRefreshSubject,
    assess_production_market_revision,
    build_production_refresh_plan,
)
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.refresh.cn_sina import (
    AkshareSinaDailySeriesProvider,
    _canonicalize_sina_frames,
)
from style_rotation.data.refresh.contracts import load_daily_refresh_policy
from style_rotation.data.refresh.planning import ProviderFetchRequest
from style_rotation.data.revision.contracts import publish_market_daily_revision


def test_cn_production_lanes_share_simple_market_and_instrument_identity() -> None:
    assert PRODUCTION_LANES["cn_etf_style9_plus_star1"].market_key == "CN"
    assert PRODUCTION_LANES["cn_etf_style9_plus_star1"].instrument_family == "etf"
    assert PRODUCTION_LANES["cn_etf_industry6"].market_key == "CN"
    assert PRODUCTION_LANES["cn_etf_industry6"].instrument_family == "etf"
    policy = load_daily_refresh_policy("CN")
    assert policy.timezone == "Asia/Shanghai"
    assert policy.safe_delay_after_close_minutes == 120


def test_cn_sina_cleaner_reconstructs_cash_and_split_actions() -> None:
    history = pd.DataFrame(
        {
            "session_date": pd.to_datetime(
                ["2021-03-10", "2021-03-11", "2021-03-12", "2021-03-15"]
            ),
            "open_raw": [60.0, 6.10, 6.20, 6.30],
            "high_raw": [61.0, 6.20, 6.30, 6.40],
            "low_raw": [59.0, 6.00, 6.10, 6.20],
            "close_raw": [60.5, 6.15, 6.25, 6.35],
            "volume_raw": [100.0, 980.0, 990.0, 1000.0],
        }
    )
    actions = pd.DataFrame(
        {
            "effective_date": pd.to_datetime(
                ["1900-01-01", "2021-03-11", "2021-03-15"]
            ),
            "price_scale": [1.0, 9.795076135, 9.795076135],
            "cash_offset": [0.0, 0.0, 0.08],
        }
    )
    canonical = _canonicalize_sina_frames(
        history,
        actions,
        payload_hash="a" * 64,
        provider_symbol="sz159909",
        listing_sid=str(uuid.uuid4()),
        security_sid=str(uuid.uuid4()),
        as_of_at=datetime(2026, 9, 7, tzinfo=UTC),
        end_exclusive=date(2021, 3, 16),
    )

    assert canonical["split_ratio"].iloc[1] == 9.795076135
    assert canonical["cash_dividend"].iloc[-1] == 0.08
    assert canonical["volume_provider_split_normalized"].iloc[1] == pytest.approx(
        100.0502687772115
    )
    assert canonical[["open_adj", "high_adj", "low_adj", "close_adj"]].notna().all(
        axis=None
    )


def test_curated_broad_hfq_candidate_is_inverted_before_v024_publication() -> None:
    frame = pd.DataFrame(
        {
            "open": [2.4 * 0.5 + 0.3],
            "high": [2.6 * 0.5 + 0.3],
            "low": [2.3 * 0.5 + 0.3],
            "close": [2.5 * 0.5 + 0.3],
            "volume": [200.0],
            "price_scale": [0.5],
            "cash_offset": [0.3],
        }
    )

    raw = _restore_raw_from_hfq_candidate(frame)

    assert raw.loc[0, "close_raw"] == pytest.approx(2.5)
    assert raw.loc[0, "volume"] == pytest.approx(100.0)


def test_cn_provider_preserves_both_exact_upstream_responses() -> None:
    bodies = {
        "klc_kl.js": b'var x="history";',
        "hfq.js": b'var x={"total":1,"data":[]}',
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = next(value for key, value in bodies.items() if str(request.url).endswith(key))
        return httpx.Response(200, content=body, request=request)

    provider = AkshareSinaDailySeriesProvider(transport=httpx.MockTransport(handler))
    request = ProviderFetchRequest(
        subject_key="listing",
        provider_symbol="SH510300",
        start=date(2026, 8, 1),
        end_exclusive=date(2026, 9, 5),
        request_fingerprint="b" * 64,
    )
    response = provider.fetch(request)
    envelope = json.loads(response.payload)

    assert envelope["provider_symbol"] == "sh510300"
    assert (
        base64.b64decode(envelope["responses"]["history"]["payload_base64"])
        == bodies["klc_kl.js"]
    )
    assert (
        base64.b64decode(envelope["responses"]["actions"]["payload_base64"])
        == bodies["hfq.js"]
    )
    assert response.response_metadata["akshare_version"] == "1.18.94"


def test_cn_plan_uses_the_cn_provider_without_redefining_etf_research_labels() -> None:
    subject = {
        "security_sid": uuid.uuid4(),
        "listing_sid": uuid.uuid4(),
        "provider_key": "akshare_sina",
        "provider_symbol": "SH510300",
        "market_key": "CN",
        "venue_mic": "XSHG",
        "currency": "CNY",
        "calendar_key": "XSHG",
        "listing_valid_from": date(2012, 5, 28),
    }
    sessions = tuple(item.date() for item in pd.bdate_range("2026-08-17", "2026-09-04"))
    plan = build_production_refresh_plan(
        lane="cn_etf_style9_plus_star1",
        universe_definition_id=uuid.uuid4(),
        membership_revision_id=uuid.uuid4(),
        target_session=sessions[-1],
        calendar_sessions=sessions,
        asset_history_retention_sessions=3,
        subjects=(ProductionRefreshSubject.model_validate(subject),),
        provider_contract_fingerprint="c" * 64,
        cleaning_fingerprint="d" * 64,
        calendar_revision_fingerprint="e" * 64,
        parent_market_revision_fingerprint=None,
        expected_head_generation=None,
        knowledge_cutoff_at=datetime(2026, 9, 7, tzinfo=UTC),
    )

    assert plan.market_key == "CN"
    assert plan.instrument_family == "etf"
    assert plan.subjects[0].provider_key == "akshare_sina"


def test_cn_quality_tolerates_sparse_nontrading_gaps_and_separates_quotability(
    tmp_path,
) -> None:
    sessions = tuple(item.date() for item in pd.bdate_range("2026-07-27", periods=30))
    subject = ProductionRefreshSubject(
        security_sid=uuid.uuid4(),
        listing_sid=uuid.uuid4(),
        provider_key="akshare_sina",
        provider_symbol="SH510300",
        market_key="CN",
        venue_mic="XSHG",
        currency="CNY",
        calendar_key="XSHG",
        listing_valid_from=date(2012, 5, 28),
    )
    plan = build_production_refresh_plan(
        lane="cn_etf_style9_plus_star1",
        universe_definition_id=uuid.uuid4(),
        membership_revision_id=uuid.uuid4(),
        target_session=sessions[-1],
        calendar_sessions=sessions,
        asset_history_retention_sessions=20,
        subjects=(subject,),
        provider_contract_fingerprint="1" * 64,
        cleaning_fingerprint="2" * 64,
        calendar_revision_fingerprint="3" * 64,
        parent_market_revision_fingerprint=None,
        expected_head_generation=None,
        knowledge_cutoff_at=datetime(2026, 9, 7, tzinfo=UTC),
    )
    frame = _cn_canonical_frame(subject, sessions, omit_session=sessions[-5])
    manifest = publish_market_daily_revision(
        object_root=tmp_path / "objects",
        manifest_root=tmp_path / "manifests",
        dataset_key="market_daily_bar",
        frame=frame,
        generation_fingerprint=plan.fingerprint,
        schema_fingerprint="4" * 64,
        cleaning_version_fingerprint=plan.cleaning_fingerprint,
        source_identity_by_subject={str(subject.listing_sid): ("5" * 64,)},
    )

    report = assess_production_market_revision(
        plan=plan,
        manifest=manifest,
        frame=frame.reset_index(),
    )

    assert report.status == "passed"
    assert report.eligibility[0].is_quotable is True
    assert report.eligibility[0].is_tradable is True
    assert any(
        item.reason_code == "cn_listing_history_has_explicit_nontrading_gaps"
        for item in report.findings
    )

    zero_latest = _cn_canonical_frame(subject, sessions, zero_latest=True)
    zero_manifest = publish_market_daily_revision(
        object_root=tmp_path / "zero-objects",
        manifest_root=tmp_path / "zero-manifests",
        dataset_key="market_daily_bar",
        frame=zero_latest,
        generation_fingerprint="6" * 64,
        schema_fingerprint="4" * 64,
        cleaning_version_fingerprint=plan.cleaning_fingerprint,
        source_identity_by_subject={str(subject.listing_sid): ("7" * 64,)},
    )
    zero_report = assess_production_market_revision(
        plan=plan,
        manifest=zero_manifest,
        frame=zero_latest.reset_index(),
    )
    decision = zero_report.eligibility[0]
    assert zero_report.status == "passed"
    assert decision.is_quotable is True
    assert decision.is_tradable is False
    assert decision.freshness_state == "fresh"


def _cn_canonical_frame(
    subject: ProductionRefreshSubject,
    sessions: tuple[date, ...],
    *,
    omit_session: date | None = None,
    zero_latest: bool = False,
) -> pd.DataFrame:
    selected = [session for session in sessions if session != omit_session]
    count = len(selected)
    volume = [100.0] * count
    if zero_latest:
        volume[-1] = 0.0
    frame = pd.DataFrame(
        {
            "listing_sid": [str(subject.listing_sid)] * count,
            "session_date": pd.to_datetime(selected),
            "security_sid": [str(subject.security_sid)] * count,
            "currency": ["CNY"] * count,
            "open_provider_split_normalized": [4.0] * count,
            "high_provider_split_normalized": [4.1] * count,
            "low_provider_split_normalized": [3.9] * count,
            "close_provider_split_normalized": [4.0] * count,
            "close_as_traded": [4.0] * count,
            "volume_provider_split_normalized": volume,
            "cash_dividend": [0.0] * count,
            "capital_gain_distribution": [0.0] * count,
            "split_ratio": [0.0] * count,
            "source_as_of_at": [datetime(2026, 9, 7, tzinfo=UTC)] * count,
            "source_row_fingerprint": ["8" * 64] * count,
        }
    ).set_index(["listing_sid", "session_date"])
    return build_total_return_panel(frame)
