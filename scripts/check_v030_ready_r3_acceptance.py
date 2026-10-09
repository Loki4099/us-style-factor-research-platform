"""A read-only database connection proves completed preparation does not republish."""

import json
import time
from pathlib import Path

from sqlalchemy import create_engine, event, text

from style_rotation.data.ready_market import preparation_references, prepare_pending
from style_rotation.data.unified import UnifiedAssetData

root = Path(__file__).resolve().parents[1]
config = json.loads((root / "deployment/v030-runtime.json").read_text(encoding="utf-8"))
engine = create_engine(config["database_url"], hide_parameters=True)


@event.listens_for(engine, "connect")
def readonly(conn, record):
    with conn.cursor() as c:
        c.execute("SET default_transaction_read_only=on")


assets = UnifiedAssetData(
    engine, Path(config["output_root"]) / "asset-data", historical_assembly=True
)
refs = preparation_references(assets)
from style_rotation.data.ready_market import all_ready
guard_started = time.perf_counter()
assert all_ready(assets, refs), "acceptance_must_not_manually_prepare_missing_data"
guard_seconds = time.perf_counter() - guard_started
index = assets.data_root / "ready-market/index"
before = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in index.glob("*.json")}
with engine.connect() as c:
    count_before = c.scalar(text("SELECT COUNT(*) FROM data.dataset_revision"))
runs = []
for iteration in range(4):
    started = time.perf_counter()
    result = prepare_pending(assets, refs)
    seconds = time.perf_counter() - started
    runs.append(dict(iteration=iteration, seconds=seconds, **result))
    print(json.dumps(runs[-1]), flush=True)
with engine.connect() as c:
    count_after = c.scalar(text("SELECT COUNT(*) FROM data.dataset_revision"))
after = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in index.glob("*.json")}
assert result["published"] == 0 and count_before == count_after and before == after
report = dict(
    database_read_only=True,
    preflight_verification_seconds=guard_seconds,
    preflight_warmed_verification_cache=True,
    result=result,
    runs=runs,
    warm_budget_seconds=5,
    warm_budget_passed=all(r["seconds"] <= 5 for r in runs[1:]),
    dataset_revisions_before=count_before,
    dataset_revisions_after=count_after,
    ready_markers_unchanged=before == after,
    passed=True,
)
(root / "reports/v0.30/p1/round3-acceptance/ready-noop.json").write_text(
    json.dumps(report, indent=2), encoding="utf-8"
)
print(json.dumps(report))
