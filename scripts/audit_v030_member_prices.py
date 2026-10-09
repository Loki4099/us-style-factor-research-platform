"""Check published files and normalized facts before requesting historical member prices."""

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
from style_rotation.runtime.continuous import expected_session


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    changes = json.loads(
        (root / "reports/v0.30/p1/membership-corrections-20260930.json").read_bytes()
    )
    engine = create_engine(cfg["database_url"])
    pools = AssetPoolService(engine)
    lane = PRODUCTION_LANES["us_stock_sp500"]
    research = pools.resolve(
        profile="research_backtest", activation_channel=lane.research_source_channel
    )
    production = pools.resolve(
        profile="production_current", activation_channel=lane.activation_channel
    )
    target = expected_session("US")
    start = research.coverage_end + timedelta(days=1)
    events = [x for x in changes["events"] if x.get("candidate_security_sid")]
    ids = [x["candidate_security_sid"] for x in events]
    with engine.connect() as c:
        listings = [
            dict(x)
            for x in c.execute(
                text(
                    "SELECT security_sid,listing_sid,venue_mic FROM catalog.listing "
                    "WHERE security_sid=ANY(CAST(:ids AS uuid[]))"
                ),
                dict(ids=ids),
            ).mappings()
        ]
        revisions = [
            dict(x)
            for x in c.execute(
                text("""SELECT DISTINCT r.dataset_revision_id,
            r.revision_fingerprint,r.coverage_start,r.coverage_end
            FROM data.asset_pool_release a
            JOIN data.asset_pool_data_binding b USING(data_binding_set_id)
            JOIN data.dataset_revision r USING(dataset_revision_id)
            WHERE a.universe_definition_id IN (:research,:production)
              AND b.dataset_role='valuation_market' ORDER BY r.coverage_end"""),
                dict(
                    research=research.universe_definition_id,
                    production=production.universe_definition_id,
                ),
            ).mappings()
        ]
        facts = list(
            c.execute(
                text("""SELECT listing_sid,session_date FROM data.market_observation_revision
            WHERE listing_sid=ANY(CAST(:ids AS uuid[])) AND session_date BETWEEN :start AND :end
            AND close>0 GROUP BY listing_sid,session_date"""),
                dict(ids=[str(x["listing_sid"]) for x in listings], start=start, end=target),
            )
        )
    by_listing = {str(x["listing_sid"]): str(x["security_sid"]) for x in listings}
    days = {sid: set() for sid in ids}
    fact_days = {sid: set() for sid in ids}
    for listing, day in facts:
        fact_days[by_listing[str(listing)]].add(day)
    reader = DatasetRevisionReader(
        engine, data_contract_sha256=current_contract_component_sha256("data_contracts")
    )
    read_results = []
    for revision in revisions:
        lo, hi = max(start, revision["coverage_start"]), min(target, revision["coverage_end"])
        if lo > hi:
            continue
        record = dict(revision=str(revision["dataset_revision_id"]), through=str(hi))
        read_results.append(record)
        try:
            with engine.connect() as c:
                subjects = set(
                    c.execute(
                        text(
                            "SELECT DISTINCT "
                            "jsonb_array_elements_text(subject_scope->'subject_keys') "
                            "FROM data.dataset_revision_partition WHERE dataset_revision_id=:id"
                        ),
                        dict(id=revision["dataset_revision_id"]),
                    ).scalars()
                ) & set(by_listing)
            if not subjects:
                record.update(status="no_matching_listings", rows=0)
                continue
            result = reader.read(
                dataset_revision_id=revision["dataset_revision_id"],
                revision_fingerprint=revision["revision_fingerprint"],
                data_root=Path(cfg["output_root"]) / "asset-data",
                request=DatasetReadRequest(
                    start=lo,
                    end=hi,
                    subject_keys=tuple(sorted(subjects)),
                    columns=("listing_sid", "session_date", "close_as_traded"),
                ),
            )
            frame = result.frame
            positive = pd.to_numeric(frame.close_as_traded, errors="coerce")
            frame = frame.loc[positive.gt(0) & positive.lt(float("inf"))]
            for listing, group in frame.groupby("listing_sid"):
                days[by_listing[str(listing)]].update(pd.to_datetime(group.session_date).dt.date)
            record.update(
                status="verified", rows=len(frame), objects_verified=result.verified_object_count
            )
        except (ValueError, FileNotFoundError, LookupError) as error:
            record.update(status="blocked", reason=str(error).splitlines()[0][:180])
    sessions = [s.session_date for s in XNYSCalendarGenerator().generate(start, target).sessions]
    assets = []
    for entry in events:
        event = entry["event"]
        sid = entry["candidate_security_sid"]
        effective = date.fromisoformat(event["effective_date"])
        required = [
            d
            for d in sessions
            if (d < effective if event["action"] == "deletion" else d >= effective)
        ]
        file_days = days[sid]
        available = file_days | fact_days[sid]
        missing = sorted(set(required) - available)
        assets.append(
            dict(
                symbol=event["symbol"],
                security_sid=sid,
                identity_status=entry["identity_status"],
                listing_count=sum(str(x["security_sid"]) == sid for x in listings),
                required_member_sessions=len(required),
                verified_file_sessions=len(set(required) & file_days),
                normalized_fact_sessions=len(set(required) & fact_days[sid]),
                missing_sessions=missing,
                missing_count=len(missing),
                pre_entry_warmup_requires_separate_check=event["action"] == "addition",
                post_exit_valuation_requires_separate_check=event["action"] == "deletion",
            )
        )
    report = dict(
        checked_at=datetime.now(UTC),
        start=start,
        target=target,
        assets=assets,
        reads=read_results,
        coverage_only_not_price_basis_or_identity_admission=True,
        release_activated=False,
    )
    path = root / "reports/v0.30/p1/member-price-gaps-20260930.json"
    path.write_text(json.dumps(report, default=str, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            [
                dict(
                    symbol=x["symbol"],
                    missing=x["missing_count"],
                    files=x["verified_file_sessions"],
                    listings=x["listing_count"],
                )
                for x in assets
            ]
        )
    )
    engine.dispose()


if __name__ == "__main__":
    main()
