"""Audit corrected members against unified security histories, with batched file reads."""

import json
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import create_engine, text

from style_rotation.data.revision.reader import DatasetReadRequest
from style_rotation.data.unified import UnifiedAssetData


def main():
    root = Path(__file__).resolve().parents[1]
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    svc = UnifiedAssetData(engine, Path(cfg["output_root"]) / "asset-data")
    known = datetime.now(UTC)
    members = svc.membership(UUID("25a42f6f-758e-5a23-aacc-58bb4a2bbb87"), as_of=date(2026, 9, 28))
    refs = {}
    failures = []
    for sid in members["security_sids"]:
        try:
            refs[sid] = svc.security_reference(sid, as_of=date(2026, 9, 29), known_at=known)
        except (ValueError, LookupError) as error:
            failures.append(dict(security_sid=sid, error=str(error)))
    scopes = {}
    for ref in refs.values():
        for part in ref.parts:
            for source in (*part.history, part):
                value = scopes.setdefault(
                    source.dataset_revision_id,
                    dict(fingerprint=source.revision_fingerprint, listings=set()),
                )
                value["listings"].add(str(part.listing_sid))
    columns = (
        "listing_sid",
        "security_sid",
        "session_date",
        "close_as_traded",
        "close_adj",
        "open_provider_split_normalized",
        "high_provider_split_normalized",
        "low_provider_split_normalized",
        "close_provider_split_normalized",
        "volume_provider_split_normalized",
        "cash_dividend",
        "capital_gain_distribution",
        "split_ratio",
    )
    cached = {}
    for rid, scope in scopes.items():
        frame = svc.reader.read(
            dataset_revision_id=rid,
            revision_fingerprint=scope["fingerprint"],
            data_root=svc.data_root,
            request=DatasetReadRequest(
                subject_keys=tuple(sorted(scope["listings"])), columns=columns
            ),
        ).frame
        frame["listing_sid"] = frame.listing_sid.astype(str)
        cached[rid] = (frame, frame.groupby("listing_sid", sort=False).indices)

    def read(**kw):
        frame, indices = cached[kw["dataset_revision_id"]]
        listing = kw["request"].subject_keys[0]
        return SimpleNamespace(frame=frame.iloc[indices[listing]].copy())

    svc.reader = SimpleNamespace(read=read)
    passed = []
    with engine.connect() as c:
        names = {
            str(r.security_sid): r.name
            for r in c.execute(text("SELECT security_sid,name FROM catalog.security"))
        }
    for sid, ref in refs.items():
        try:
            frame = svc.read_security(ref)
            if frame.session_date.max().date() != date(2026, 9, 29):
                raise ValueError("asset_price_not_current")
            passed.append(
                dict(
                    security_sid=sid,
                    name=names.get(sid),
                    start=str(frame.session_date.min().date()),
                    end=str(frame.session_date.max().date()),
                    rows=len(frame),
                    input_fingerprint=ref.fingerprint,
                )
            )
        except (ValueError, LookupError, KeyError) as error:
            failures.append(dict(security_sid=sid, name=names.get(sid), error=str(error)))
    report = dict(
        checked_at=known.isoformat(),
        membership_as_of="2026-09-28",
        price_target="2026-09-29",
        members=len(members["security_sids"]),
        passed_count=len(passed),
        failures=failures,
        passed=passed,
        consumer_migration_complete=False,
        full_history_certified=False,
    )
    (root / "reports/v0.30/p1/unified-security-coverage-20260930.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(json.dumps({k: v for k, v in report.items() if k != "passed"}))
    engine.dispose()


if __name__ == "__main__":
    main()
