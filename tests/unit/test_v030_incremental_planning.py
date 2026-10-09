import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pandas as pd


def load():
    name = "w2_production_refresh"
    spec = importlib.util.spec_from_file_location(
        name, Path("scripts/refresh_v024_production_asset_pool.py")
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_grouped_watermark_keeps_overlap_and_recovers_internal_gap():
    module = load()
    sid = UUID(int=1)
    days = tuple(d.date() for d in pd.bdate_range("2026-09-01", periods=10))
    plan = SimpleNamespace(
        acquisition_start=days[0],
        asset_history_sessions=days,
        subjects=(SimpleNamespace(listing_sid=sid, listing_valid_from=days[0]),),
    )
    frame = pd.DataFrame(
        {"listing_sid": [str(sid)] * 8, "session_date": pd.to_datetime(days[:8]), "close": [1] * 8}
    ).set_index(["listing_sid", "session_date"])
    result = module.incremental_starts(plan, {str(sid): frame}, 3)
    assert result[str(sid)] == days[5]
    gap = frame.drop(index=(str(sid), pd.Timestamp(days[2])))
    assert module.incremental_starts(plan, {str(sid): gap}, 3)[str(sid)] == days[2]
    assert module.incremental_starts(plan, {}, 3)[str(sid)] == days[0]
