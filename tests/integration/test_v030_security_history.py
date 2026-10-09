import json
import os
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.unified import UnifiedAssetData

pytestmark = pytest.mark.integration


def test_real_hubb_and_eqr_histories_are_current_and_old_revisions_preserved():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    svc = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
    cutoff = datetime.now(UTC)
    eqr = svc.security_reference(
        UUID("e9d6af5d-8c33-5697-9d9c-57ed828c87ac"), as_of=date(2026, 9, 29), known_at=cutoff
    )
    combined = svc.read_security(eqr)
    assert combined.session_date.min().date() == date(2004, 12, 31)
    assert combined.session_date.max().date() == date(2026, 9, 29)
    assert not combined.session_date.duplicated().any()
    assert set(combined.security_sid.astype(str)) == {str(eqr.security_sid)}
    assert len(eqr.identities) == 1
    legacy = svc.read(
        svc.reference(
            UUID("cd1afe4f-67a4-5232-9494-13264bdbf56e"),
            "market_daily_bar",
            revision_id=UUID("bc713e56-dd38-5551-89ed-c7e973a38356"),
        )
    )
    assert legacy.session_date.max().date() == date(2026, 6, 30)
    hubb = svc.security_reference(
        UUID("b6f23285-49f8-5430-b324-38e6baf374fb"), as_of=date(2026, 9, 29), known_at=cutoff
    )
    assert svc.read_security(hubb).session_date.max().date() == date(2026, 9, 29)
    with engine.connect() as c:
        sid = c.scalar(
            text("SELECT security_sid FROM catalog.security WHERE security_key='v024:aapl'")
        )
    if sid is not None:
        aapl = svc.security_reference(sid, as_of=date(2026, 9, 29), known_at=cutoff)
        assert svc.read_security(aapl).session_date.max().date() == date(2026, 9, 29)
    for security, expected in [
        ("8ef4e083-b1f1-5963-8907-843ee6ffc75c", "1a2933cc-8b6b-54ba-b332-6e8064025fa9"),
        ("9499af42-10ec-5532-817e-c375c6193d3c", "7251401b-5121-52bf-a603-e5f96c38177e"),
    ]:
        pinned = svc.security_reference(security, as_of=date(2026, 9, 29), known_at=cutoff)
        assert len(pinned.listing_transitions) == 1
        series = svc.read_security(pinned)
        assert series.trading_listing_sid.iloc[-1] == expected
        transfer = pinned.listing_transitions[0]
        prior = series.loc[series.session_date.dt.date < transfer.effective_from]
        assert set(prior.trading_listing_sid) == {str(transfer.from_listing_sid)}
    engine.dispose()


def test_real_transfer_graph_remains_current_for_prior_weekly_signal():
    from dataclasses import replace
    from types import SimpleNamespace

    from style_rotation.experiment.run_context import RunContextService

    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    try:
        assets = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
        sid = UUID("eb2f1858-532c-5d8a-b47b-608b1b96dcd9")
        ref = assets.security_reference(sid, as_of=date(2026, 10, 6), known_at=datetime.now(UTC))
        assert len(ref.parts) == 2 and len(ref.listing_transitions) == 1
        admitted = max(
            [
                *(p.knowledge_cutoff_at for p in ref.parts),
                *(h.knowledge_cutoff_at for p in ref.parts for h in p.history),
                *(t.known_at for t in ref.listing_transitions),
            ]
        )
        ref = replace(ref, as_of=date(2026, 10, 2), knowledge_cutoff=admitted)
        context = SimpleNamespace(
            activation_channel="research_us_stock_sp500_historical",
            unified_valuation=(ref,),
            unified_catalog=(),
            unified_investment=None,
            available_security_sids=(sid,),
            lifecycle_events=(),
            window=SimpleNamespace(result_end_session=ref.as_of),
        )
        service = object.__new__(RunContextService)
        service._unified_assets = assets
        service.require_current_unified_inputs(context)
        service.require_current_unified_inputs(context)
    finally:
        engine.dispose()
