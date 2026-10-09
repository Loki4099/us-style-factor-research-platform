"""Bounded W3 CN source reuse check; all DB sessions are read-only."""

import json
import time
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine, event

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.experiment.run_context import (
    ResolvedRunWindow,
    RunContextRequest,
    RunContextService,
)

root = Path(__file__).resolve().parents[1]
config = json.loads((root / "deployment/v030-runtime.json").read_text(encoding="utf-8"))
engine = create_engine(config["database_url"], hide_parameters=True)


@event.listens_for(engine, "connect")
def readonly(conn, record):
    with conn.cursor() as cursor:
        cursor.execute("SET default_transaction_read_only=on")


output = Path(config["output_root"])
service = RunContextService(
    AssetPoolService(engine),
    project_root=root,
    data_root=output / "asset-data",
    unified_assets=UnifiedAssetData(engine, output / "asset-data"),
)
window = ResolvedRunWindow(
    requested_start=date(2026, 9, 28),
    requested_end=date(2026, 9, 30),
    input_history_start=date(2026, 9, 21),
    first_factor_ready_session=date(2026, 9, 28),
    first_model_prediction_session=date(2026, 9, 28),
    first_decision_session=date(2026, 9, 28),
    first_execution_session=date(2026, 9, 29),
    last_valid_decision_session=date(2026, 9, 29),
    last_valid_execution_session=date(2026, 9, 30),
    result_end_session=date(2026, 9, 30),
)
context = service.resolve_unified(
    RunContextRequest(
        profile="research_backtest",
        activation_channel="research_cn_etf_style9_plus_star1",
        window=window,
        factor_dataset_ids=(),
    ),
    known_at=datetime.now(UTC),
)
loads = []
original = service._load_selected_inputs


def counted(*args, **kwargs):
    loads.extend(kwargs["requested_roles"])
    return original(*args, **kwargs)


service._load_selected_inputs = counted
started = time.perf_counter()
lazy = service.defer_required_inputs(context)
assert loads == []
calendar = lazy.frame("calendar")
calendar_seconds = time.perf_counter() - started
assert loads == ["calendar"]
started = time.perf_counter()
market = lazy.frame("valuation_market")
market_seconds = time.perf_counter() - started
before = list(loads)
started = time.perf_counter()
other = service.defer_required_inputs(context)
pd.testing.assert_frame_equal(other.frame("valuation_market"), market)
pd.testing.assert_frame_equal(other.frame("calendar"), calendar)
warm_seconds = time.perf_counter() - started
assert loads == before
report = dict(
    passed=True,
    database_read_only=True,
    fixed_context=context.run_context_id,
    source_loads=loads,
    rows=len(market),
    assets=len(context.available_security_sids),
    calendar_only_seconds=calendar_seconds,
    first_market_seconds=market_seconds,
    warm_read_and_parity_seconds=warm_seconds,
    cache_bytes=service._role_cache.bytes,
    cache_hits=service._role_cache.hits,
    cache_misses=service._role_cache.misses,
    os_cache_flushed=False,
    whole_experiment_benchmark=False,
)
p = root / "reports/v0.30/p1/w3/readonly-inputs.json"
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report))
