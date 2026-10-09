"""Plan candidate historical states and audit member AND post-exit valuation coverage."""

import json
from collections import Counter
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pandas as pd
from sqlalchemy import create_engine, text

from style_rotation.config.current_release import current_contract_component_sha256
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.baseline import ResearchAssetStateRow
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.ingestion.gaps import assess_release_gaps
from style_rotation.data.ingestion.historical_states import (
    audit_state_price_coverage,
    extend_historical_states,
)
from style_rotation.data.ingestion.quarantine import ResearchQuarantine, quarantine_states
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.revision.reader import DatasetReadRequest, DatasetRevisionReader


def main():
    root = Path(__file__).resolve().parents[1]
    reports = root / "reports/v0.30/p1"
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("candidate_database_required")
    lane = PRODUCTION_LANES["us_stock_sp500"]
    pools = AssetPoolService(engine)
    old = pools.resolve(
        profile="research_backtest", activation_channel=lane.research_source_channel
    )
    new = pools.resolve(profile="production_current", activation_channel=lane.activation_channel)
    member = json.loads((reports / "reviewed-membership-publication-20260930.json").read_bytes())
    review = json.loads((reports / "membership-identity-review-20260930.json").read_bytes())
    bridges = json.loads((reports / "listing-bridge-audit-20260930.json").read_bytes())
    if date.fromisoformat(member["through"]) < new.coverage_end:
        raise ValueError("reviewed_membership_not_current")
    if review["base_membership_revision"] != str(old.membership_revision_id):
        raise ValueError("historical_base_changed")
    memberships = {}
    with engine.connect() as c:
        for row in c.execute(
            text(
                "SELECT security_sid,effective_from,effective_to FROM "
                "data.universe_membership_interval WHERE membership_revision_id=:id"
            ),
            dict(id=member["membership_revision_id"]),
        ).mappings():
            memberships.setdefault(row["security_sid"], []).append(
                (row["effective_from"], row["effective_to"])
            )
        revisions = list(
            c.execute(
                text("""SELECT DISTINCT r.dataset_revision_id,
            r.revision_fingerprint,r.coverage_start,r.coverage_end
            FROM data.asset_pool_release a
            JOIN data.asset_pool_data_binding b USING(data_binding_set_id)
            JOIN data.dataset_revision r USING(dataset_revision_id)
            WHERE a.universe_definition_id=:universe AND b.dataset_role='valuation_market'
            ORDER BY r.coverage_end,r.dataset_revision_id"""),
                dict(universe=new.universe_definition_id),
            ).mappings()
        )
    prior = tuple(
        ResearchAssetStateRow(
            s.security_sid,
            s.listing_sid,
            s.effective_from,
            s.effective_to,
            s.reason_codes,
            s.is_member,
            s.has_usable_market_data,
            s.is_tradable,
            s.valuation_state,
        )
        for s in old.asset_states
    )
    listings = {}
    for s in sorted(prior, key=lambda s: s.effective_from):
        listings[s.security_sid] = s.listing_sid
    admissions = {}
    for r in review["reviews"]:
        if r["status"] != "corroborated_for_retrospective_reconstruction":
            raise ValueError("identity_not_reviewed")
        if r["event"]["action"] == "addition":
            sid = UUID(r["security_sid"])
            admissions[sid] = date.fromisoformat(r["event"]["effective_date"])
            if sid not in listings:
                options = {s.listing_sid for s in new.asset_states if s.security_sid == sid}
                if len(options) != 1:
                    raise ValueError("new_asset_listing_ambiguous")
                listings[sid] = options.pop()
    states = extend_historical_states(
        prior,
        memberships,
        listings,
        cutoff=old.coverage_end,
        target=new.coverage_end,
        admissions=admissions,
    )
    with engine.connect() as c:
        gaps = list(
            c.execute(
                text("""SELECT g.subject_key,min(g.session_date) AS starts_on,
            max(g.last_observed_at) AS observed_at
            FROM ops.collection_gap g
            JOIN data.membership_revision m ON m.artifact_id=g.scope_artifact_id
            WHERE m.universe_definition_id=:id AND g.status IN ('open','retry_wait','blocked')
            AND g.usage_profile='research_backtest' GROUP BY g.subject_key"""),
                dict(id=old.universe_definition_id),
            ).mappings()
        )
    decisions = tuple(
        ResearchQuarantine(
            UUID(r["subject_key"]),
            r["starts_on"],
            r["observed_at"],
            ("ops.collection_gap:" + r["subject_key"],),
        )
        for r in gaps
        if UUID(r["subject_key"]) in listings
    )
    states = quarantine_states(states, decisions, reconstructed_history=True)
    aliases = {}
    binding = old.binding("valuation_market")
    for check in bridges["checks"]:
        if check["old_fingerprint"] != binding.revision_fingerprint or not check[
            "status"
        ].startswith("verified_"):
            raise ValueError("bridge_not_verified_for_base")
        if (
            check["source_listing"] in aliases
            and aliases[check["source_listing"]] != check["target_listing"]
        ):
            raise ValueError("bridge_target_ambiguous")
        aliases[check["source_listing"]] = check["target_listing"]
    reader = DatasetRevisionReader(
        engine, data_contract_sha256=current_contract_component_sha256("data_contracts")
    )

    def read(revision, fingerprint, start, end):
        return reader.read(
            dataset_revision_id=revision,
            revision_fingerprint=fingerprint,
            data_root=Path(cfg["output_root"]) / "asset-data",
            request=DatasetReadRequest(
                start=start,
                end=end,
                columns=(
                    "listing_sid",
                    "session_date",
                    "close_as_traded",
                    "close_provider_split_normalized",
                ),
            ),
        )

    result = read(
        binding.dataset_revision_id,
        binding.revision_fingerprint,
        old.coverage_end - timedelta(days=20),
        old.coverage_end,
    )
    parts = [result.frame]
    sources = []
    for revision in revisions:
        if revision["coverage_end"] <= old.coverage_end:
            continue
        result = read(
            revision["dataset_revision_id"],
            revision["revision_fingerprint"],
            max(old.coverage_end + timedelta(days=1), revision["coverage_start"]),
            min(new.coverage_end, revision["coverage_end"]),
        )
        frame = result.frame.copy()
        frame["listing_sid"] = frame.listing_sid.astype(str).replace(aliases)
        parts.append(frame)
        sources.append(
            dict(
                revision=str(revision["dataset_revision_id"]),
                fingerprint=revision["revision_fingerprint"],
                objects_verified=result.verified_object_count,
            )
        )
    # Coverage only: do not use this unscaled union as a published price panel.
    prices = pd.concat(parts, ignore_index=True)
    prices["listing_sid"] = prices.listing_sid.astype(str)
    prices = prices.drop_duplicates(["listing_sid", "session_date"], keep="last")
    supplement_checks = []
    supplement_path = reports / "holding-tail-backfill-20260930.json"
    if supplement_path.exists():
        from style_rotation.data.ingestion.historical_prices import canonical_from_facts
        from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
        from style_rotation.data.ingestion.listing_bridge import bridge_listing
        from style_rotation.data.ingestion.providers import parse_yahoo_facts

        lake = DockerVolumeBlobStore()
        for record in json.loads(supplement_path.read_bytes())["results"]:
            if record["status"] != "normalized_facts_saved":
                raise ValueError("holding_supplement_not_normalized")
            with engine.connect() as c:
                snapshot = (
                    c.execute(
                        text(
                            "SELECT content_hash,subject_key FROM data.source_snapshot "
                            "WHERE snapshot_id=:id"
                        ),
                        dict(id=record["snapshot_id"]),
                    )
                    .mappings()
                    .one()
                )
                source_listings = list(
                    c.execute(
                        text(
                            "SELECT listing_sid FROM catalog.listing "
                            "WHERE security_sid=:id AND venue_mic<>'UNRESOLVED'"
                        ),
                        dict(id=snapshot["subject_key"]),
                    ).scalars()
                )
            if len(source_listings) != 1:
                raise ValueError("holding_supplement_ambiguous_listing")
            source = str(source_listings[0])
            security = UUID(snapshot["subject_key"])
            target = str(listings[security])
            bars, actions = parse_yahoo_facts(
                lake.read(snapshot["content_hash"]),
                listing_sid=source_listings[0],
                symbol=record["symbol"],
                start=date.fromisoformat(record["requested_start"]),
                end_exclusive=date.fromisoformat(record["requested_end_exclusive"]),
            )
            supplement = canonical_from_facts(
                bars, actions, security_sid=security, coordinate_through=new.coverage_end
            )
            mapped = bridge_listing(
                prices, supplement, source, target, {source: str(security), target: str(security)}
            )
            latest = pd.to_datetime(prices.loc[prices.listing_sid.eq(target), "session_date"]).max()
            tail = mapped.loc[mapped.session_date.gt(latest)]
            prices = pd.concat([prices, tail], ignore_index=True)
            supplement_checks.append(
                dict(
                    symbol=record["symbol"],
                    rows_added=len(tail),
                    snapshot_id=record["snapshot_id"],
                    content_hash=snapshot["content_hash"],
                    overlap_verified=True,
                )
            )
    sessions = [
        s.session_date
        for s in XNYSCalendarGenerator()
        .generate(old.coverage_end + timedelta(days=1), new.coverage_end)
        .sessions
    ]
    coverage = audit_state_price_coverage(states, prices, sessions, cutoff=old.coverage_end)
    with engine.connect() as c:
        assessment = assess_release_gaps(
            c, old.universe_definition_id, old.coverage_start, new.coverage_end, states
        )
    report = dict(
        checked_at=datetime.now(UTC),
        prior_release=old.asset_pool_revision_id,
        production_release=new.asset_pool_revision_id,
        membership_revision=member["membership_revision_id"],
        target=new.coverage_end,
        asset_states=[asdict(s) for s in states],
        decisions=[asdict(d) for d in decisions],
        coverage=coverage,
        source_gap_assessment=assessment,
        sources=sources,
        supplement_checks=supplement_checks,
        price_coordinates_assembled=False,
        activated=False,
    )
    (reports / "historical-state-plan-20260930.json").write_text(
        json.dumps(report, default=str, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            dict(
                states=len(states),
                quarantine_decisions=len(decisions),
                missing_price_days=len(coverage["missing"]),
                missing_by_security=dict(Counter(r["security_sid"] for r in coverage["missing"])),
                source_gaps={k: len(v) for k, v in assessment.items()},
            )
        )
    )
    engine.dispose()


if __name__ == "__main__":
    main()
