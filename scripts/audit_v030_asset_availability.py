"""Read-only inventory of trading-state migration blockers and four price samples."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine

from style_rotation.data.asset_availability import legacy_status_reference
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.experiment.compilation import _pool_sessions
from style_rotation.experiment.unified_eligibility import resolve_investment_eligibility

CHANNELS = (
    "research_us_stock_sp500_historical",
    "research_us_etf_exact20",
    "research_cn_etf_style9_plus_star1",
    "research_cn_etf_industry6",
)


def audit(engine, data_root, *, through):
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("availability_audit_requires_candidate")
    assets, pools = UnifiedAssetData(engine, data_root), AssetPoolService(engine)
    known = datetime.now(UTC)
    rows = []
    for channel in CHANNELS:
        pool = pools.resolve(profile="research_backtest", activation_channel=channel)
        if pool.membership_mode == "fixed_research_selection":
            # Fixed selections are not a historical-index head. Preserve the
            # whole fixed list, including blocked assets, for this inventory.
            historical = {i.security_sid for i in pool.membership_intervals}
            if not historical:
                historical = {i.security_sid for i in pool.asset_states}
            current = historical
            member_day = min(through, pool.coverage_end)
            selection_source = "legacy_fixed_selection"
        else:
            member = assets.membership_reference(pool.universe_definition_id)
            member_day = min(through, member.coverage_end)
            current = member.members(member_day)
            historical = {
                i.security_sid for i in member.timeline(start=member.coverage_start, end=member_day)
            }
            selection_source = "unified_membership_head"
        missing, conflicts, current_unknown, quarantined = [], [], [], []
        for sid in sorted(historical, key=str):
            try:
                ref = legacy_status_reference(pool, sid)
            except ValueError as error:
                conflicts.append(dict(security_sid=str(sid), error=str(error)))
                continue
            if not ref.intervals:
                missing.append(str(sid))
            if sid not in current:
                continue
            active = [i for i in ref.intervals if i.effective_from <= member_day < i.effective_to]
            if not active:
                current_unknown.append(str(sid))
            changes = [i for i in ref.intervals if i.effective_from <= member_day]
            blocked = False
            for change in changes:
                if change.quarantined:
                    blocked = True
                elif change.data_admitted and change.has_usable_market_data:
                    blocked = False
            if blocked:
                quarantined.append(str(sid))
        sid = (
            UUID("e9d6af5d-8c33-5697-9d9c-57ed828c87ac")
            if channel == CHANNELS[0]
            else sorted(pool.available_security_sids, key=str)[0]
        )
        sessions = _pool_sessions(
            pools,
            pool,
            data_root=data_root,
            visible=frozenset((sid,)),
            coverage_start=date(2026, 6, 1),
            coverage_end=through,
        )
        selection = InvestmentScope("manual_members", security_sids=(sid,)).timeline(
            None, start=sessions[0], end=sessions[-1]
        )
        result = resolve_investment_eligibility(
            assets,
            selection,
            (legacy_status_reference(pool, sid),),
            known_at=known,
            sessions=sessions,
            factor_history_sessions=5,
            model_readiness_sessions=0,
        )
        value = result.asset_inputs[0]

        def last(days):
            return str(days[-1]) if days else None

        rows.append(
            dict(
                channel=channel,
                selection_source=selection_source,
                pool_revision_id=str(pool.asset_pool_revision_id),
                state_source_kind="legacy_pool_state_bridge_v1",
                member_evidence_through=str(member_day),
                historical_members=len(historical),
                current_members=len(current),
                missing_historical_status=missing,
                conflicting_status=conflicts,
                current_status_unknown=current_unknown,
                current_quarantined=quarantined,
                sample=dict(
                    security_sid=str(sid),
                    calendar_sessions=len(sessions),
                    last_valid_price=last(value.valid_price_sessions),
                    last_usable_price=last(value.availability.usable_sessions),
                    last_tradable_status=last(value.availability.tradable_sessions),
                    unknown_status_sessions=len(value.unknown_trading_sessions),
                    quarantine_sessions=len(value.quarantined_sessions),
                    qualification_fingerprint=result.qualification.fingerprint,
                    input_fingerprint=value.reference.fingerprint,
                    last_decision_qualified=result.qualification.timeline.decision_qualified[-1],
                ),
            )
        )
    return dict(
        checked_at=known.isoformat(),
        price_target=str(through),
        channels=rows,
        compiler_default_migrated=False,
        independent_status_feed=False,
        full_system_acceptance=False,
        price_samples_only=True,
    )


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    try:
        report = audit(engine, Path(cfg["output_root"]) / "asset-data", through=date(2026, 9, 29))
        path = root / "reports/v0.30/p1/asset-availability-20260930.json"
        path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        for row in report["channels"]:
            print(
                json.dumps(
                    dict(
                        channel=row["channel"],
                        historical=row["historical_members"],
                        missing_status=len(row["missing_historical_status"]),
                        conflicts=len(row["conflicting_status"]),
                        current_unknown=len(row["current_status_unknown"]),
                        current_quarantined=len(row["current_quarantined"]),
                        sample=row["sample"],
                    )
                )
            )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
