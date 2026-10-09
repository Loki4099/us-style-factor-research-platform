"""Bounded W1 live parity check. Metadata only; all DB sessions read-only."""

import json
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from sqlalchemy import create_engine, event, text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.security_history import pin_security_histories, pin_security_history
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.product.run_revision import candidate_inputs

root = Path(__file__).resolve().parents[1]
config = json.loads((root / "deployment/v030-runtime.json").read_text(encoding="utf-8"))
engine = create_engine(config["database_url"], hide_parameters=True)


@event.listens_for(engine, "connect")
def readonly(conn, _):
    with conn.cursor() as c:
        c.execute("SET default_transaction_read_only=on")
        c.execute("SET statement_timeout='30s'")


calls = []


@event.listens_for(engine, "before_cursor_execute")
def count(*args):
    calls.append(1)


assets = UnifiedAssetData(engine, Path(config["output_root"]) / "asset-data")
with engine.connect() as c:
    ids = tuple(
        c.scalars(
            text(
                "SELECT DISTINCT l.security_sid FROM catalog.listing l "
                "JOIN data.asset_dimension_head h USING(listing_sid) ORDER BY 1 LIMIT 24"
            )
        )
    )
known = datetime.now(UTC)
missing = uuid4()
ids = (*ids, missing)
calls.clear()
started = perf_counter()
batch = pin_security_histories(assets, ids, as_of=known.date(), known_at=known)
batch_time, batch_calls = perf_counter() - started, len(calls)
calls.clear()
started = perf_counter()
errors = []
for sid in ids:
    try:
        single = pin_security_history(assets, sid, as_of=known.date(), known_at=known)
    except LookupError as exc:
        if str(exc) == "security_history_missing":
            single = None
        else:
            raise
    if single != batch[sid]:
        errors.append(str(sid))
report = dict(
    database_read_only=True,
    subjects=len(ids),
    missing_subjects=1,
    batch_calls=batch_calls,
    batch_seconds=batch_time,
    single_calls=len(calls),
    single_seconds=perf_counter() - started,
    unequal_subjects=errors,
    passed=not errors and batch[missing] is None,
)
calls.clear()
started = perf_counter()
statuses = assets.status_references(ids)
status_calls, status_time = len(calls), perf_counter() - started
for sid in ids:
    try:
        one = assets.status_reference(sid)
    except LookupError as exc:
        if str(exc) != "asset_status_head_missing":
            raise
        one = None
    assert one == statuses[sid]
report["status_batch_calls"] = status_calls
report["status_batch_seconds"] = status_time
report["status_parity_passed"] = True
assert status_calls == 3
products = json.loads((root / "reports/v0.30/p1/w0/products.json").read_text(encoding="utf-8"))
configuration = products[0]["resolved_configuration"]
a = candidate_inputs(engine, unified=True, configuration=configuration)
b = candidate_inputs(engine, unified=True, configuration=configuration)
assert a == b
report["scoped_envelope"] = {
    "policy": a["policy"],
    "stable": True,
    "fingerprint": sha256_hexdigest(a),
}
out = root / "reports/v0.30/p1/w1"
out.mkdir(parents=True, exist_ok=True)
(out / "reference-parity.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report))
assert report["passed"] and batch_calls == 4
