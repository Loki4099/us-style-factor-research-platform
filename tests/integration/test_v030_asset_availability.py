"""Candidate stored-data checks; no refresh, publication, or runtime switch."""

import json
import os
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import create_engine

from style_rotation.data.asset_availability import legacy_status_reference, read_availability
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.experiment.compilation import _pool_sessions
from style_rotation.experiment.unified_eligibility import resolve_investment_eligibility

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "channel,security",
    [
        ("research_us_stock_sp500_historical", "e9d6af5d-8c33-5697-9d9c-57ed828c87ac"),
        ("research_us_etf_exact20", None),
        ("research_cn_etf_style9_plus_star1", None),
        ("research_cn_etf_industry6", None),
    ],
)
def test_stored_prices_and_statuses_remain_separate(channel, security, monkeypatch):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        root = Path(cfg["output_root"]) / "asset-data"
        pools = AssetPoolService(engine)
        assets = UnifiedAssetData(engine, root)
        pool = pools.resolve(profile="research_backtest", activation_channel=channel)
        sid = UUID(security) if security else sorted(pool.available_security_sids, key=str)[0]
        known = datetime.now(UTC)
        sessions = _pool_sessions(
            pools,
            pool,
            data_root=root,
            visible=frozenset((sid,)),
            coverage_start=date(2026, 6, 1),
            coverage_end=date(2026, 9, 29),
        )
        scope = InvestmentScope("manual_members", security_sids=(sid,)).timeline(
            None, start=sessions[0], end=sessions[-1]
        )
        status = legacy_status_reference(pool, sid)
        result = resolve_investment_eligibility(
            assets,
            scope,
            (status,),
            known_at=known,
            sessions=sessions,
            factor_history_sessions=5,
            model_readiness_sessions=0,
        )
        evidence = result.asset_inputs[0]
        assert evidence.valid_price_sessions[-1] == date(2026, 9, 29)
        assert result.qualification.selection.security_sids == (sid,)
        if security:
            assert evidence.quarantined_sessions
            assert date(2026, 9, 29) not in evidence.availability.usable_sessions
            assert not result.qualification.timeline.decision_qualified[-1]
        else:
            assert not evidence.quarantined_sessions
            assert evidence.availability.usable_sessions[-1] == date(2026, 9, 29)
            assert result.qualification.timeline.decision_qualified[-1]
        monkeypatch.setattr(
            assets, "security_reference", lambda *a, **kw: pytest.fail("head lookup")
        )
        assert read_availability(assets, evidence.reference, sessions=sessions) == evidence
    finally:
        engine.dispose()
