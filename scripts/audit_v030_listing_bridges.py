"""Verify all proposed listing bridges against latest available accepted revisions."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import create_engine, text

from style_rotation.config.current_release import current_contract_component_sha256
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.ingestion.listing_bridge import (
    bridge_listing,
    repair_truncated_split_coordinate,
)
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.revision.reader import DatasetReadRequest, DatasetRevisionReader

COLUMNS = (
    "listing_sid",
    "session_date",
    "close_as_traded",
    "close_provider_split_normalized",
    "split_ratio",
)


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
    preflight = json.loads(
        (root / "reports/v0.30/p1/research-tail-preflight-20260930.json").read_bytes()
    )
    if preflight["research_revision"] != str(old.asset_pool_revision_id):
        raise ValueError("bridge_audit_research_head_changed")
    with engine.connect() as c:
        identities = {
            str(r[0]): str(r[1])
            for r in c.execute(text("SELECT listing_sid,security_sid FROM catalog.listing"))
        }
        revisions = list(
            c.execute(
                text("""SELECT DISTINCT r.dataset_revision_id,
            r.revision_fingerprint,r.coverage_start,r.coverage_end
            FROM data.asset_pool_release a
            JOIN data.asset_pool_data_binding b USING(data_binding_set_id)
            JOIN data.dataset_revision r USING(dataset_revision_id)
            WHERE a.universe_definition_id=:universe AND b.dataset_role='valuation_market'
            ORDER BY r.coverage_end DESC,r.dataset_revision_id"""),
                dict(universe=new.universe_definition_id),
            ).mappings()
        )
    targets = {}
    for state in old.asset_states:
        if state.population_available:
            targets.setdefault(str(state.security_sid), set()).add(str(state.listing_sid))
    pending = {
        source
        for asset in preflight["assets"]
        if asset["listing_transition_requires_review"]
        for source in asset["listing_ids"]
        if source not in targets.get(asset["security_sid"], set())
    }
    reader = DatasetRevisionReader(
        engine, data_contract_sha256=current_contract_component_sha256("data_contracts")
    )
    binding = old.binding("valuation_market")
    data_root = Path(cfg["output_root"]) / "asset-data"
    history = reader.read(
        dataset_revision_id=binding.dataset_revision_id,
        revision_fingerprint=binding.revision_fingerprint,
        data_root=data_root,
        request=DatasetReadRequest(
            start=old.coverage_end - timedelta(days=20), end=old.coverage_end, columns=COLUMNS
        ),
    ).frame
    checks = []
    for revision in revisions:
        if not pending:
            break
        with engine.connect() as c:
            subjects = (
                set(
                    c.execute(
                        text(
                            "SELECT DISTINCT "
                            "jsonb_array_elements_text(subject_scope->'subject_keys') "
                            "FROM data.dataset_revision_partition WHERE dataset_revision_id=:id"
                        ),
                        dict(id=revision["dataset_revision_id"]),
                    ).scalars()
                )
                & pending
            )
        if not subjects:
            continue
        result = reader.read(
            dataset_revision_id=revision["dataset_revision_id"],
            revision_fingerprint=revision["revision_fingerprint"],
            data_root=data_root,
            request=DatasetReadRequest(
                start=old.coverage_end - timedelta(days=20),
                end=revision["coverage_end"],
                subject_keys=tuple(sorted(subjects)),
                columns=COLUMNS,
            ),
        )
        for source in sorted(subjects):
            sid = identities[source]
            for target in sorted(targets[sid]):
                if source == target:
                    continue
                record = dict(
                    security_sid=sid,
                    source_listing=source,
                    target_listing=target,
                    source_revision=str(revision["dataset_revision_id"]),
                    source_fingerprint=revision["revision_fingerprint"],
                    old_fingerprint=binding.revision_fingerprint,
                )
                try:
                    bridge_listing(history, result.frame, source, target, identities)
                    record["status"] = "verified_overlap"
                except ValueError as error:
                    record.update(status="blocked", reason=str(error))
                    if str(error) == "listing_bridge_as_traded_prices_differ":
                        full = reader.read(
                            dataset_revision_id=binding.dataset_revision_id,
                            revision_fingerprint=binding.revision_fingerprint,
                            data_root=data_root,
                            request=DatasetReadRequest(subject_keys=(target,), columns=COLUMNS),
                        ).frame
                        try:
                            corrected, events = repair_truncated_split_coordinate(
                                full, result.frame, source, target, identities
                            )
                            record.update(
                                status="verified_after_candidate_basis_repair",
                                repair_events=events,
                                corrected_rows=len(corrected),
                                normalized_prices_changed=False,
                                old_revision_changed=False,
                            )
                        except ValueError as repair_error:
                            record["repair_failure"] = str(repair_error)
                checks.append(record)
        pending -= subjects
    report = dict(
        checked_at=datetime.now(UTC),
        checks=checks,
        uncovered_sources=sorted(pending),
        catalog_changed=False,
        published=False,
    )
    (root / "reports/v0.30/p1/listing-bridge-audit-20260930.json").write_text(
        json.dumps(report, default=str, indent=2), encoding="utf-8"
    )
    print(
        json.dumps(
            dict(
                checked=len(checks),
                passed=sum(r["status"] == "verified_overlap" for r in checks),
                repaired=[
                    r for r in checks if r["status"] == "verified_after_candidate_basis_repair"
                ],
                blocked=[r for r in checks if r["status"] == "blocked"],
                uncovered=sorted(pending),
            ),
            default=str,
        )
    )
    engine.dispose()


if __name__ == "__main__":
    main()
