"""Run standard recovery admission on stored data and record exact evidence."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pandas as pd
from sqlalchemy import create_engine

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.asset_status import AssetStatusRepository
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.reviewed_gaps import allowed_gap_sessions, load_reviewed_history_states
from style_rotation.data.status_recovery import recover_available_quarantines
from style_rotation.data.unified import UnifiedAssetData


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_required")
    try:
        assets = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
        pools = AssetPoolService(engine)
        repo = AssetStatusRepository(engine)
        pool = pools.resolve(
            profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
        )
        sid = UUID("e9d6af5d-8c33-5697-9d9c-57ed828c87ac")
        before = repo.reference(sid)
        result = recover_available_quarantines(engine, assets, pool)
        recovered = repo.reference(sid)
        assert repo.reference(sid, revision_id=before.source_revision_id) == before
        assert not any(i.quarantined for i in recovered.intervals)
        # The compatibility publisher may retry with its old quarantine rows.
        after = repo.adopt_legacy(pool, sid, expected_head=recovered.source_revision_id)
        assert not any(i.quarantined for i in after.intervals)
        assert repo.adopt_legacy(pool, sid, expected_head=after.source_revision_id) == after
        production = pools.resolve(
            profile="production_current", activation_channel="production_us_stock_sp500_current"
        )
        fsid = UUID("18bc22b2-9842-5649-ba65-44d835472fa4")
        sessions = tuple(
            d.session_date
            for d in XNYSCalendarGenerator()
            .generate(production.coverage_start, production.coverage_end)
            .sessions
        )
        known = datetime.now(UTC)
        plan = SimpleNamespace(
            subjects=(SimpleNamespace(security_sid=fsid),),
            asset_history_sessions=sessions,
            target_session=production.coverage_end,
            knowledge_cutoff_at=known,
        )
        refs = load_reviewed_history_states(engine, plan)
        assert len(refs) == 1
        allowed = allowed_gap_sessions(
            refs[0], sessions=sessions, target_session=plan.target_session, known_at=known
        )
        prices = assets.read_security(
            assets.security_reference(fsid, as_of=plan.target_session, known_at=known)
        )
        missing = set(sessions) - set(pd.to_datetime(prices.session_date).dt.date)
        assert missing == allowed == {date(2025, 11, 12)}
        report = dict(
            checked_at=known.isoformat(),
            recovery=result,
            eqr=dict(
                before=str(before.source_revision_id),
                recovery_head=str(recovered.source_revision_id),
                after_legacy_retry=str(after.source_revision_id),
                old_reference_unchanged=True,
                legacy_retry_reused=True,
                quarantine_remaining=False,
            ),
            fisv=dict(
                reviewed_missing_sessions=sorted(str(d) for d in missing),
                status_reference=str(refs[0].source_revision_id),
                current_quote_missing=False,
                gate_fix_connected_to_refresh=True,
                legacy_release_republished=False,
            ),
            data_acquisition=False,
            market_files_copied=False,
            compiler_default_migrated=False,
            full_system_acceptance=False,
        )
        (root / "reports/v0.30/p1/gap-recovery-20260930.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(json.dumps(report, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
