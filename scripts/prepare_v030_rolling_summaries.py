"""Explicit legacy summary preparation; read-only DB, no product recalculation."""

import gc
import json
import time
from pathlib import Path

from sqlalchemy import create_engine, event, text

from style_rotation.runtime.integrity import confined
from style_rotation.runtime.rolling_artifact import adapt_legacy, read_summary

root = Path(__file__).resolve().parents[1]
config = json.loads((root / "deployment/v030-runtime.json").read_text(encoding="utf-8"))
engine = create_engine(config["database_url"], hide_parameters=True)


@event.listens_for(engine, "connect")
def readonly(conn, record):
    with conn.cursor() as c:
        c.execute("SET default_transaction_read_only=on")


with engine.connect() as c:
    records = [
        dict(r)
        for r in c.execute(
            text("""
        SELECT DISTINCT ON (r.product_key) r.product_key,r.product_version_id,
            r.input_fingerprint,r.object_path,r.content_hash
        FROM product.rolling_backtest r
        JOIN product.product_definition d ON d.product_key=r.product_key
        JOIN product.deployment dep USING(product_definition_id)
        WHERE r.product_version_id=dep.deployed_product_version_id
        ORDER BY r.product_key,r.created_at DESC
    """)
        ).mappings()
    ]
allowed = (Path(config["output_root"]) / "rolling-backtests").resolve()
results = []
for record in records:
    started = time.perf_counter()
    result = dict(product_key=record["product_key"], source_sha256=record["content_hash"])
    try:
        path = Path(record["object_path"]).resolve()
        path = confined(allowed, path.relative_to(allowed))
        result["adaptation"] = adapt_legacy(path, record["content_hash"])
        summary = read_summary(path, record["content_hash"])
        assert summary["metadata"]["product_version_id"] == str(record["product_version_id"])
        assert summary["metadata"]["input_fingerprint"] == record["input_fingerprint"]
        result["passed"] = True
    except Exception as exc:
        result.update(passed=False, error_type=type(exc).__name__, error=str(exc))
    result["seconds"] = time.perf_counter() - started
    results.append(result)
    print(json.dumps(result), flush=True)
    gc.collect()
report = dict(
    database_read_only=True,
    business_heads_changed=False,
    results=results,
    passed=bool(results) and all(r["passed"] for r in results),
)
(root / "reports/v0.30/p1/w4/legacy-preparation.json").write_text(
    json.dumps(report, indent=2), encoding="utf-8"
)
if not report["passed"]:
    raise SystemExit(1)
