"""Same W0 parent sample; offline grouped maintenance planning only."""

import ast
import hashlib
import json
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pyarrow.parquet as pq

root = Path(__file__).resolve().parents[1]
w0 = json.loads((root / "reports/v0.30/p1/w0/maintenance.json").read_text(encoding="utf-8"))
path = Path(w0["input"]["manifest"])
assert hashlib.sha256(path.read_bytes()).hexdigest() == w0["input"]["sha256"]
manifest = json.loads(path.read_bytes())
frame = pd.concat(
    [
        pq.ParquetFile(path.parent.parent / "objects" / p["relative_object_path"])
        .read()
        .to_pandas()
        for p in manifest["partitions"]
    ],
    ignore_index=True,
)
frame["session_date"] = pd.to_datetime(frame.session_date)
frame = frame.set_index(["listing_sid", "session_date"]).sort_index()
source = root / "scripts/refresh_v024_production_asset_pool.py"
tree = ast.parse(source.read_text(encoding="utf-8"))
nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "incremental_starts"]
namespace = {"pd": pd, "date": date}
exec(
    compile(
        ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), str(source), "exec"
    ),
    namespace,
)
first = frame.index.get_level_values("session_date").min().date()
subjects = tuple(
    SimpleNamespace(listing_sid=s, listing_valid_from=first)
    for s in frame.index.get_level_values("listing_sid").unique()
)
plan = SimpleNamespace(
    acquisition_start=first,
    asset_history_sessions=sorted(set(frame.index.get_level_values("session_date").date)),
    subjects=subjects,
)
times = []
for _ in range(3):
    start = time.perf_counter()
    groups = {str(s): g for s, g in frame.groupby(level="listing_sid", sort=False)}
    starts = namespace["incremental_starts"](plan, groups, 10)
    times.append(time.perf_counter() - start)
report = dict(
    parent_manifest_sha256=w0["input"]["sha256"],
    subjects=len(subjects),
    rows=len(frame),
    grouped_planning_seconds=times,
    includes_grouping=True,
    excludes_parent_read=True,
    starts_count=len(starts),
    function_source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
)
(root / "reports/v0.30/p1/round3-acceptance/planning-benchmark.json").write_text(
    json.dumps(report, indent=2), encoding="utf-8"
)
print(json.dumps(report))
