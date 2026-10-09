"""Read-only W2 projection parity and bounded-read check on existing facts."""

import json
import time
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from sqlalchemy import create_engine, event

from style_rotation.data.ready_market import _path, key_for, preparation_references, read_ready
from style_rotation.data.unified import UnifiedAssetData

root = Path(__file__).resolve().parents[1]
config = json.loads((root / "deployment/v030-runtime.json").read_text(encoding="utf-8"))
engine = create_engine(config["database_url"], hide_parameters=True)


@event.listens_for(engine, "connect")
def readonly(conn, record):
    with conn.cursor() as c:
        c.execute("SET default_transaction_read_only=on")
        c.execute("SET statement_timeout='30s'")


legacy = UnifiedAssetData(
    engine, Path(config["output_root"]) / "asset-data", historical_assembly=True
)
ready = UnifiedAssetData(engine, legacy.data_root)
refs = preparation_references(legacy)
# Deliberately include rolling ancestry and reviewed identity bridges.
selected = []
for predicate in (
    lambda r: any(p.history for p in r.parts),
    lambda r: bool(r.identities),
    lambda r: bool(r.listing_transitions),
    lambda r: True,
):
    for r in refs:
        if predicate(r) and r not in selected and _path(ready, key_for(r)).exists():
            selected.append(r)
            break
samples = []
for ref in selected:
    start = time.perf_counter()
    expected = legacy.read_security(ref)
    legacy_seconds = time.perf_counter() - start
    if expected.empty:
        continue
    dates = pd.to_datetime(expected.session_date).dt.date
    left = sorted(set(dates))[-min(20, len(set(dates)))]
    columns = ("session_date", "close_adj", "close_as_traded", "security_sid")

    def forbidden(*args, **kwargs):
        raise AssertionError("consumer reconstructed source history")

    with (
        patch("style_rotation.data.market_history.extend_listing_history", forbidden),
        patch("style_rotation.data.security_history.combine_security_history", forbidden),
    ):
        start = time.perf_counter()
        actual = ready.read_security(ref)
        ready_seconds = time.perf_counter() - start
        start = time.perf_counter()
        short = read_ready(ready, ref, start=left, columns=columns)
        short_seconds = time.perf_counter() - start
    economic = [c for c in expected.columns if c != "source_dataset_revision_id"]
    pd.testing.assert_frame_equal(
        expected[economic].reset_index(drop=True),
        actual[economic].reset_index(drop=True),
        check_dtype=False,
        check_exact=False,
        rtol=1e-10,
        atol=1e-12,
    )
    pd.testing.assert_frame_equal(
        expected.loc[dates >= left, list(columns)].reset_index(drop=True),
        short.reset_index(drop=True),
        check_dtype=False,
        check_exact=False,
        rtol=1e-10,
        atol=1e-12,
    )
    samples.append(
        dict(
            security_sid=str(ref.security_sid),
            key=key_for(ref),
            rows=len(actual),
            short_rows=len(short),
            history_parts=sum(len(p.history) for p in ref.parts),
            aliases=len(ref.identities),
            transitions=len(ref.listing_transitions),
            legacy_seconds=legacy_seconds,
            ready_seconds=ready_seconds,
            short_seconds=short_seconds,
        )
    )
report = dict(
    database_read_only=True,
    zero_consumer_reconstruction=True,
    samples=samples,
    parity_rtol=1e-10,
    parity_atol=1e-12,
    passed=True,
)
path = root / "reports/v0.30/p1/w2/reader-parity.json"
path.write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report))
