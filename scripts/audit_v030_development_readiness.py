"""Read-only development inventory; does not run the full acceptance suite."""

import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.asset_selection import resolve_asset_selection
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.data.universe_identity import membership_universe


def main():
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_required")
    try:
        pools = AssetPoolService(engine)
        assets = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
        with engine.connect() as c:
            c.execute(text("SET TRANSACTION READ ONLY"))
            states = set(
                c.execute(text("SELECT security_sid FROM data.asset_status_head")).scalars()
            )
            priced = set(
                c.execute(
                    text(
                        "SELECT DISTINCT l.security_sid FROM catalog.listing l "
                        "JOIN data.asset_dimension_head h USING(listing_sid) "
                        "WHERE dimension_key='market_daily_bar'"
                    )
                ).scalars()
            )
            products = [
                dict(r)
                for r in c.execute(
                    text(
                        "SELECT v.product_version_id,v.production_activation_channel,"
                        "v.resolved_configuration FROM product.product_version v "
                        "JOIN product.deployment d "
                        "ON d.deployed_product_version_id=v.product_version_id "
                        "WHERE d.lifecycle_state='active' ORDER BY v.product_version_id"
                    )
                ).mappings()
            ]
        channels = []
        for active in pools.list_active():
            pool = pools.resolve(
                profile=active.profile, activation_channel=active.activation_channel
            )
            row = dict(
                profile=pool.profile,
                channel=pool.activation_channel,
                coverage_start=pool.coverage_start,
                coverage_end=pool.coverage_end,
                available_identities=len(pool.available_security_sids),
                state_identities=len({s.security_sid for s in pool.asset_states}),
                membership_mode=pool.membership_mode,
            )
            if pool.membership_mode in {
                "historical_membership",
                "current_snapshot",
                "reconstructed",
                "pit",
            }:
                try:
                    universe = membership_universe(assets, pool)
                    row["legacy_universe_id"] = pool.universe_definition_id
                    row["membership_universe_id"] = universe
                    row["logical_pool_bridge_applied"] = universe != pool.universe_definition_id
                    ref = assets.membership_reference(universe)
                except LookupError as error:
                    if error.args != ("unified_membership_head_missing",):
                        raise
                    row["membership_error"] = str(error)
                    channels.append(row)
                    continue
                start, end = (
                    max(pool.coverage_start, ref.coverage_start),
                    min(pool.coverage_end, ref.coverage_end),
                )
                selected = resolve_asset_selection(
                    assets,
                    InvestmentScope("historical_pool", ref.universe_id),
                    start=start,
                    end=end,
                    membership_reference=ref,
                )
                expected = set(selected.timeline.security_sids)
                row.update(
                    membership_start=ref.coverage_start,
                    membership_end=ref.coverage_end,
                    expected_identities=len(expected),
                    missing_master_identities=sorted(str(s) for s in selected.missing_master),
                    missing_listing_identities=sorted(str(s) for s in selected.missing_listing),
                    missing_legacy_selection=sorted(
                        str(s) for s in expected - pool.available_security_sids
                    ),
                    extra_legacy_selection=sorted(
                        str(s) for s in pool.available_security_sids - expected
                    ),
                    missing_independent_status=sorted(str(s) for s in expected - states),
                    without_direct_price_head_count=len(expected - priced),
                )
            channels.append(row)
        report = dict(
            checked_at=datetime.now(UTC),
            channels=channels,
            products=[
                dict(
                    version=r["product_version_id"],
                    channel=r["production_activation_channel"],
                    framework="framework_selection" in r["resolved_configuration"],
                    research_selection="research_framework_selection"
                    in r["resolved_configuration"],
                )
                for r in products
            ],
            full_acceptance_started=False,
            direct_head_absence_is_not_delisting_or_proven_missing_price=True,
        )
        target = Path("reports/v0.30/p1/development-readiness-bridge-20261001.json")
        target.write_text(json.dumps(report, default=str, indent=2) + "\n", encoding="utf-8")
        print(
            json.dumps(
                dict(
                    active_products=len(products),
                    channels=[
                        {k: len(v) if isinstance(v, list) else v for k, v in r.items()}
                        for r in channels
                    ],
                ),
                default=str,
                indent=2,
            )
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
