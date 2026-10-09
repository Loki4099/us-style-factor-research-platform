import json
import os
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import pytest
from sqlalchemy import create_engine

from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.unified import UnifiedAssetData

pytestmark = pytest.mark.integration


def test_real_sp500_full_timeline_and_fixed_member_history_remain_distinct():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        assets = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
        universe = UUID("25a42f6f-758e-5a23-aacc-58bb4a2bbb87")
        ref = assets.membership_reference(
            universe, revision_id=UUID("692a7ec3-b260-56b6-ac48-0f4e7a2d2c6f")
        )
        scope = InvestmentScope("historical_pool", universe)
        history = scope.timeline(
            None, start=ref.coverage_start, end=ref.coverage_end, membership_reference=ref
        )
        assert len(history.members(ref.coverage_end)) == 503
        assert len(history.security_sids) > 503
        assert history.members(ref.coverage_start) != history.members(ref.coverage_end)
        assert all(
            ref.coverage_start
            <= i.effective_from
            < i.effective_to
            <= ref.coverage_end + timedelta(days=1)
            for i in history.intervals
        )
        day = assets.membership(
            universe, as_of=ref.coverage_end, revision_id=ref.membership_revision_id
        )
        assert tuple(str(s) for s in history.members(ref.coverage_end)) == day["security_sids"]
        assert day["membership_reference_fingerprint"] == ref.fingerprint
        with pytest.raises(ValueError, match="outside_evidence"):
            scope.timeline(
                None,
                start=ref.coverage_start,
                end=ref.coverage_end + timedelta(days=1),
                membership_reference=ref,
            )
        retired = next(
            s for s in history.security_sids if s not in history.members(ref.coverage_end)
        )
        # Selection does not imply tradability: it remains in the manual list,
        # while a later qualification gate must explain unusable dates.
        fixed = InvestmentScope("manual_members", security_sids=(retired,)).timeline(
            None, start=ref.coverage_start, end=ref.coverage_end
        )
        assert fixed.members(ref.coverage_end) == (retired,)
        assert retired not in history.members(ref.coverage_end)
    finally:
        engine.dispose()
