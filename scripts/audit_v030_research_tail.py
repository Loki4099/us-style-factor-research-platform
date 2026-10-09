"""Audit the entire proposed research tail using hash-verified published files.

Membership corrections are proposals, not assertions of complete historical coverage.
No prices, identities, publication heads or membership records are modified.
"""

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, text

from style_rotation.config.current_release import current_contract_component_sha256
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.revision.reader import DatasetReadRequest, DatasetRevisionReader


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    lane = PRODUCTION_LANES["us_stock_sp500"]
    pools = AssetPoolService(engine)
    old = pools.resolve(
        profile="research_backtest", activation_channel=lane.research_source_channel
    )
    new = pools.resolve(profile="production_current", activation_channel=lane.activation_channel)
    start, target = old.coverage_end + timedelta(days=1), new.coverage_end
    changes = json.loads(
        (root / "reports/v0.30/p1/membership-corrections-20260930.json").read_bytes()
    )
    assert changes["base_membership_revision"] == str(old.membership_revision_id)
    with engine.connect() as c:
        members = {}
        for r in c.execute(
            text(
                "SELECT security_sid,effective_from,effective_to FROM "
                "data.universe_membership_interval WHERE membership_revision_id=:id"
            ),
            dict(id=old.membership_revision_id),
        ).mappings():
            members.setdefault(str(r["security_sid"]), []).append(
                (r["effective_from"], r["effective_to"])
            )
        listing_map = {
            str(r[0]): str(r[1])
            for r in c.execute(text("SELECT listing_sid,security_sid FROM catalog.listing"))
        }
        names = {
            str(r[0]): r[1]
            for r in c.execute(text("SELECT security_sid,name FROM catalog.security"))
        }
        revisions = list(
            c.execute(
                text("""SELECT DISTINCT r.dataset_revision_id,
            r.revision_fingerprint,r.coverage_start,r.coverage_end
            FROM data.asset_pool_release a
            JOIN data.asset_pool_data_binding b USING(data_binding_set_id)
            JOIN data.dataset_revision r USING(dataset_revision_id)
            WHERE a.universe_definition_id IN (:old,:new) AND b.dataset_role='valuation_market'
            ORDER BY r.coverage_end"""),
                dict(old=old.universe_definition_id, new=new.universe_definition_id),
            ).mappings()
        )
    prior_listings = {}
    for state in old.asset_states:
        if state.population_available:
            prior_listings.setdefault(str(state.security_sid), set()).add(str(state.listing_sid))
    proposed = set(prior_listings)
    for event in changes["events"]:
        sid = event.get("candidate_security_sid")
        if sid and "after" in event:
            members[sid] = [
                (date.fromisoformat(a), date.fromisoformat(b) if b else None)
                for a, b in event["after"]
            ]
            if event["event"]["action"] == "addition":
                proposed.add(sid)
    available = {}
    reads = []
    reader = DatasetRevisionReader(
        engine, data_contract_sha256=current_contract_component_sha256("data_contracts")
    )
    for revision in revisions:
        lo, hi = max(start, revision["coverage_start"]), min(target, revision["coverage_end"])
        if lo > hi:
            continue
        result = reader.read(
            dataset_revision_id=revision["dataset_revision_id"],
            revision_fingerprint=revision["revision_fingerprint"],
            data_root=Path(cfg["output_root"]) / "asset-data",
            request=DatasetReadRequest(
                start=lo, end=hi, columns=("listing_sid", "session_date", "close_as_traded")
            ),
        )
        frame = result.frame
        prices = pd.to_numeric(frame.close_as_traded, errors="coerce")
        frame = frame.loc[prices.gt(0) & prices.lt(float("inf"))]
        for listing, group in frame.groupby("listing_sid"):
            available.setdefault(str(listing), set()).update(
                pd.to_datetime(group.session_date).dt.date
            )
        reads.append(
            dict(
                revision=str(revision["dataset_revision_id"]),
                fingerprint=revision["revision_fingerprint"],
                objects_verified=result.verified_object_count,
                rows=len(frame),
            )
        )
    sessions = [s.session_date for s in XNYSCalendarGenerator().generate(start, target).sessions]
    results = []
    for sid in sorted(proposed):
        required = {
            d
            for d in sessions
            if any(a <= d and (b is None or d < b) for a, b in members.get(sid, ()))
        }
        if not required:
            continue
        listings = {lid for lid, security in listing_map.items() if security == sid}
        seen = set().union(*(available.get(lid, set()) for lid in listings))
        missing = sorted(required - seen)
        used = {lid for lid in listings if available.get(lid, set()) & required}
        prior = prior_listings.get(sid, set())
        results.append(
            dict(
                security_sid=sid,
                name=names.get(sid),
                previously_admitted=bool(prior),
                required_sessions=len(required),
                missing_sessions=missing,
                listing_ids=sorted(used),
                listing_transition_requires_review=bool(prior and used - prior),
                new_asset_requires_warmup_admission=not bool(prior),
            )
        )
    report = dict(
        checked_at=datetime.now(UTC),
        research_revision=old.asset_pool_revision_id,
        production_revision=new.asset_pool_revision_id,
        start=start,
        target=target,
        asset_count=len(results),
        assets=results,
        reads=reads,
        membership_complete=False,
        price_basis_verified=False,
        post_exit_holding_coverage_verified=False,
        activated=False,
    )
    path = root / "reports/v0.30/p1/research-tail-preflight-20260930.json"
    path.write_text(json.dumps(report, default=str, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            dict(
                assets=len(results),
                missing_assets=[
                    dict(name=r["name"], missing=len(r["missing_sessions"]))
                    for r in results
                    if r["missing_sessions"]
                ],
                listing_transitions=sum(r["listing_transition_requires_review"] for r in results),
                new_assets=sum(r["new_asset_requires_warmup_admission"] for r in results),
            )
        )
    )
    engine.dispose()


if __name__ == "__main__":
    main()
