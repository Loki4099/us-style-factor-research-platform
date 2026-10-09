# ruff: noqa: F811
from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import uuid4

import pandas as pd
import pytest

from style_rotation.data.asset_pool import AssetPoolLifecycleEvent
from style_rotation.data.investment_scope import ProductInvestmentScopes
from style_rotation.experiment.framework_session import FrameworkSubmit
from style_rotation.product.validity import compile_product_maintenance
from tests.unit.test_v025_framework_session import service  # noqa: F401
from tests.unit.test_v030_compile_snapshot import bundle


def test_durable_manual_maintenance_settles_existing_holding_and_stops_new_targets(
    service, monkeypatch
):
    # SQL invalidation guards are separately exercised in a rollback transaction.
    # This fixture supplies that durable invalidation to the actual compiler/simulator.
    draft, _ = bundle(service)
    sid = next(
        s.security_sid for s in service.pools.pool.asset_states if s.security_key == "fixture-1"
    )
    stop = date(2007, 1, 8)
    event = AssetPoolLifecycleEvent(
        uuid4(),
        uuid4(),
        sid,
        "cash_merger",
        datetime(2007, 1, 5, tzinfo=UTC),
        stop,
        date(2007, 1, 5),
        stop,
        {
            "settlement_leg_count": 1,
            "settlement_legs": [
                {
                    "leg_kind": "cash",
                    "currency": service.pools.pool.asset_states[0].currency,
                    "valuation_policy": "fixed_cash",
                    "target_security_id": None,
                    "quantity_per_source_share": None,
                    "cash_amount_per_source_share": "1.0",
                }
            ],
        },
        "a" * 64,
    )
    service.pools.pool = replace(service.pools.pool, lifecycle_events=(event,))
    monkeypatch.setattr(
        ProductInvestmentScopes, "validate", lambda *a: SimpleNamespace(security_sids=(sid,))
    )
    engine = SimpleNamespace(
        connect=lambda: nullcontext(SimpleNamespace(scalar=lambda *a, **k: stop))
    )
    service.unified_inputs = True
    compiled = compile_product_maintenance(
        service, engine, SimpleNamespace(product_version_id=uuid4()), draft, actor="terminal-test"
    )
    plan = service.plans[compiled.compiled_id]
    assert plan.maintenance_stop_before == stop
    task = service.submit(
        FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid4()),
        actor="terminal-test",
    )
    service.lane.submit(lambda: None).result(timeout=30)
    actual = service.get(task.task_id, actor="terminal-test")
    assert actual.status == "completed", service.task_detail(
        task.task_id, actor="terminal-test"
    ).branch_failures
    result = service.scheduler.get(task.task_id).result
    assert len(result.backtests) == 2
    assert all(t.plan.decisions for t in result.targets)
    assert all(d.execution_session < stop for t in result.targets for d in t.plan.decisions)
    for path in result.backtests:
        holdings = path.holdings
        assert not holdings[pd.to_datetime(holdings.session_date).dt.date < stop].empty
        assert holdings[pd.to_datetime(holdings.session_date).dt.date >= stop].empty
        tail = path.daily_path[pd.to_datetime(path.daily_path.session_date).dt.date >= stop]
        assert not tail.empty
        assert all(value == pytest.approx(1.0) for value in tail.reserve_weight)
        assert pd.Timestamp(path.daily_path.session_date.max()).date() == compiled.end
