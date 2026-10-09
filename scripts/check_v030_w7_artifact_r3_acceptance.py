"""W4 fixed W0 artifact conversion/read checks; no DB or product-head changes."""

import gc
import hashlib
import json
import shutil
import time
from pathlib import Path

from style_rotation.runtime.rolling_artifact import (
    FILES,
    adapt_legacy,
    publish,
    read_complete,
    read_summary,
)

root = Path(__file__).resolve().parents[1]
base = json.loads((root / "reports/v0.30/p1/w0/artifact.json").read_text(encoding="utf-8"))["input"]
source = Path(base["path"])
FILES.verify(source, base["hash"], size=base["bytes"], force=True)
out = source.parent / "r3-validation"
assert shutil.disk_usage(source.parent).free >= 50 * 1024**3
started = time.perf_counter()
document = json.loads(source.read_bytes())
load_seconds = time.perf_counter() - started
paths = document.pop("paths")
common = paths[0].pop("provenance")
for item in paths[1:]:
    assert item.pop("provenance") == common
expected_common = hashlib.sha256(
    json.dumps(common, sort_keys=True, separators=(",", ":"), default=str).encode()
).hexdigest()
gc.collect()
started = time.perf_counter()
path, digest = publish(out, document, paths, common)
publish_seconds = time.perf_counter() - started
expected = json.dumps(dict(document, paths=paths), sort_keys=True, default=str)
del common, paths
collect = gc.collect()
restored = read_complete(path, digest)
common = restored["paths"][0].pop("provenance")
assert (
    hashlib.sha256(
        json.dumps(common, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()
    == expected_common
)
for item in restored["paths"][1:]:
    assert item.pop("provenance") == common
assert json.dumps(restored, sort_keys=True, default=str) == expected
del restored, common, expected
gc.collect()
reads = []
for _ in range(3):
    before = FILES.hashed_bytes
    started = time.perf_counter()
    summary = read_summary(path, digest)
    reads.append(
        dict(seconds=time.perf_counter() - started, hashed_bytes=FILES.hashed_bytes - before)
    )
manifest = json.loads(path.read_bytes())
bytes_new = path.stat().st_size + sum(
    r["bytes"] for r in [manifest["evidence"], manifest["summary"], *manifest["paths"]]
)
started = time.perf_counter()
adaptation = adapt_legacy(source, base["hash"])
adapt_seconds = time.perf_counter() - started
gc.collect()
legacy_reads = []
for _ in range(3):
    before = FILES.hashed_bytes
    started = time.perf_counter()
    old = read_summary(source, base["hash"])
    legacy_reads.append(
        dict(seconds=time.perf_counter() - started, hashed_bytes=FILES.hashed_bytes - before)
    )
assert old["paths"] == summary["paths"]
report = dict(
    passed=True,
    source=base,
    new_manifest=str(path),
    new_sha256=digest,
    new_bytes=bytes_new,
    source_load_seconds=load_seconds,
    publish_seconds=publish_seconds,
    summary_bytes=manifest["summary"]["bytes"],
    warm_reads=reads,
    legacy_adaptation=adaptation,
    legacy_adaptation_seconds=adapt_seconds,
    legacy_warm_reads=legacy_reads,
    full_parity=True,
    shared_provenance_objects=1,
    summary_target_met=all(r["seconds"] <= 1 for r in reads + legacy_reads),
    serialization_target_met=publish_seconds <= 10,
    storage_target_met=bytes_new <= 650_000_000,
    business_heads_changed=False,
    os_cache_flushed=False,
)
(root / "reports/v0.30/p1/round3-acceptance/artifact-benchmark.json").write_text(
    json.dumps(report, indent=2), encoding="utf-8"
)
print(json.dumps(report), flush=True)
