"""Read-only evidence review after independent status adoption."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.experiment.compilation import _pool_sessions
from style_rotation.experiment.unified_eligibility import resolve_investment_eligibility


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_required")
    try:
        assets = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
        pools = AssetPoolService(engine)
        lane = PRODUCTION_LANES["us_stock_sp500"]
        research = pools.resolve(
            profile="research_backtest", activation_channel=lane.research_source_channel
        )
        production = pools.resolve(
            profile="production_current", activation_channel=lane.activation_channel
        )
        known = datetime.now(UTC)
        samples = []
        for symbol, sid, pool in (
            ("HUBB", UUID("b6f23285-49f8-5430-b324-38e6baf374fb"), production),
            ("EQR", UUID("e9d6af5d-8c33-5697-9d9c-57ed828c87ac"), research),
            ("FISV", UUID("18bc22b2-9842-5649-ba65-44d835472fa4"), research),
        ):
            sessions = _pool_sessions(
                pools,
                pool,
                data_root=assets.data_root,
                visible=frozenset((sid,)),
                coverage_start=date(2026, 6, 1),
                coverage_end=date(2026, 9, 29),
            )
            selection = InvestmentScope("manual_members", security_sids=(sid,)).timeline(
                None, start=sessions[0], end=sessions[-1]
            )
            result = resolve_investment_eligibility(
                assets,
                selection,
                known_at=known,
                sessions=sessions,
                factor_history_sessions=5,
                model_readiness_sessions=0,
            )
            item = result.asset_inputs[0]
            samples.append(
                dict(
                    symbol=symbol,
                    security_sid=str(sid),
                    status_revision_id=str(item.reference.status.source_revision_id),
                    price_revision_ids=[
                        str(p.dataset_revision_id) for p in item.reference.price.parts
                    ],
                    calendar_sessions=len(sessions),
                    valid_price_sessions=len(item.valid_price_sessions),
                    missing_price_sessions=[
                        str(d) for d in sessions if d not in item.valid_price_sessions
                    ],
                    unknown_status_sessions=len(item.unknown_trading_sessions),
                    quarantined_sessions=len(item.quarantined_sessions),
                    last_valid_price=str(item.valid_price_sessions[-1]),
                    last_usable=str(item.availability.usable_sessions[-1])
                    if item.availability.usable_sessions
                    else None,
                    tradable_sessions=len(item.availability.tradable_sessions),
                    first_status_interval=str(item.reference.status.intervals[0].effective_from),
                    last_decision_qualified=result.qualification.timeline.decision_qualified[-1],
                    qualification_fingerprint=result.qualification.fingerprint,
                )
            )
        prior = json.loads(
            (root / "reports/v0.30/p1/asset-availability-20260930.json").read_bytes()
        )
        missing = set(prior["channels"][0]["missing_historical_status"])
        with engine.connect() as c:
            priced = set(
                str(s)
                for s in c.execute(
                    text(
                        "SELECT DISTINCT l.security_sid FROM catalog.listing l "
                        "JOIN data.asset_dimension_head h USING(listing_sid) "
                        "WHERE dimension_key='market_daily_bar'"
                    )
                ).scalars()
            )
            states = set(
                str(s)
                for s in c.execute(
                    text("SELECT security_sid FROM data.asset_status_head")
                ).scalars()
            )
            lifecycle = set(
                str(s)
                for s in c.execute(
                    text("SELECT DISTINCT security_sid FROM catalog.security_lifecycle_event")
                ).scalars()
            )
            aliases = set(
                str(s)
                for s in c.execute(
                    text("SELECT alias_security_sid FROM catalog.security_identity_resolution")
                ).scalars()
            )
        remaining = missing - states
        report = dict(
            checked_at=known.isoformat(),
            samples=samples,
            missing_legacy_status_count=len(missing),
            now_has_independent_status=sorted(missing & states),
            remaining_without_status=len(remaining),
            remaining_with_price_head=sorted(remaining & priced),
            remaining_without_price_head_count=len(remaining - priced),
            remaining_with_lifecycle_evidence=sorted(remaining & lifecycle),
            remaining_with_alias_evidence=sorted(remaining & aliases),
            conclusions=dict(
                hubb="Latest 2026-09-29 status admitted; no historical tradability backcast.",
                eqr=(
                    "Stored unified prices cover every checked session; "
                    "quarantine recovery requires a separate reviewed revision."
                ),
                fisv=(
                    "Production retention-history quality rejection conflicts with holding status; "
                    "source rejected, not a delisting finding."
                ),
            ),
            compiler_default_migrated=False,
            full_system_acceptance=False,
        )
        (root / "reports/v0.30/p1/asset-status-review-20260930.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        print(json.dumps(report, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
