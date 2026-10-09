"""Explicit existing-fact preparation. No providers, updater, products or new containers."""

import argparse
import json
import shutil
import time
from pathlib import Path

from sqlalchemy import create_engine

from style_rotation.data.ready_market import preparation_references, prepare_security, verify_ready
from style_rotation.data.unified import UnifiedAssetData

parser = argparse.ArgumentParser()
parser.add_argument("--limit", type=int)
parser.add_argument("--verify-only", action="store_true")
parser.add_argument("--adopt-legacy", action="store_true")
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
config = json.loads((root / "deployment/v030-runtime.json").read_text(encoding="utf-8"))
engine = create_engine(config["database_url"], hide_parameters=True)
assert engine.url.database == "style_rotation_v030_candidate"
output = Path(config["output_root"])
if not args.verify_only and shutil.disk_usage(output).free < 50 * 1024**3:
    raise RuntimeError("W0 minimum free space unavailable")
if args.adopt_legacy:
    from style_rotation.data.ingestion.research import bootstrap_shared_history
    from style_rotation.data.production import PRODUCTION_LANES

    bootstrap_shared_history(engine, output, tuple(PRODUCTION_LANES))
assets = UnifiedAssetData(engine, output / "asset-data", historical_assembly=True)
started = time.perf_counter()
references = preparation_references(assets)
selected = references if args.limit is None else references[: args.limit]
report = dict(
    policy="W2 existing-fact preparation",
    total_references=len(references),
    selected=len(selected),
    published=0,
    reused=0,
    errors=[],
    complete=False,
    blocked=getattr(assets, "preparation_blocked", []),
)
path = (
    root
    / "reports/v0.30/p1/w2"
    / ("ready-verify.json" if args.verify_only else "ready-prepare.json")
)
path.parent.mkdir(parents=True, exist_ok=True)
for i, ref in enumerate(selected):
    try:
        if args.verify_only:
            verify_ready(assets, ref)
            status = "reused"
        else:
            status = prepare_security(assets, ref)["status"]
        report[status] += 1
    except Exception as error:
        report["errors"].append(
            dict(
                security_sid=str(ref.security_sid),
                error_type=type(error).__name__,
                error=str(error).split("[SQL:")[0][:300],
            )
        )
    report.update(processed=i + 1, seconds=time.perf_counter() - started)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if (i + 1) % 25 == 0 or i + 1 == len(selected):
        print(
            json.dumps({k: v for k, v in report.items() if k not in {"errors", "blocked"}}),
            flush=True,
        )
report["complete"] = not report["errors"] and args.limit is None
path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print("errors", len(report["errors"]), flush=True)
if report["errors"]:
    print(json.dumps(report["errors"][:3], ensure_ascii=False), flush=True)
    raise SystemExit(1)
