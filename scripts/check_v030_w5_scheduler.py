"""W5 rollback-only task transitions and read-only dependency snapshot parity."""

import json
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import create_engine, event, text

from style_rotation.product.run_revision import candidate_inputs
from style_rotation.runtime.pipeline_worker import PipelineWorker

root = Path(__file__).resolve().parents[1]
cfg = json.loads((root / "deployment/v030-runtime.json").read_text())
engine = create_engine(cfg["database_url"], hide_parameters=True)
checks = []
subject = "w5-rollback:" + str(uuid4())
with engine.connect() as connection:
    transaction = connection.begin()

    class IsolatedEngine:
        url = engine.url

        @contextmanager
        def begin(self):
            with connection.begin_nested():
                yield connection

    worker = PipelineWorker(
        SimpleNamespace(
            state=SimpleNamespace(runtime_engine=IsolatedEngine(), runtime_output=root)
        ),
        "unused",
    )

    def rows():
        return list(
            connection.execute(
                text("SELECT * FROM ops.pipeline_task WHERE subject=:s ORDER BY updated_at"),
                dict(s=subject),
            ).mappings()
        )

    calls = []

    def bad(key):
        calls.append(key)
        raise ValueError("invalid_strategy_configuration")

    try:
        worker.task("backtest", subject, "old", bad)
        worker.task("backtest", subject, "old", bad)
        assert len(calls) == 1 and rows()[0]["state"] == "blocked"
        checks.append("deterministic_same_input_not_repeated")
        worker.code_identity += "changed"
        worker.task("backtest", subject, "old", bad)
        assert len(calls) == 2 and sorted(r["state"] for r in rows()) == ["blocked", "superseded"]
        checks.append("code_change_releases_blocker_and_coalesces")
        done = []

        def good(key):
            done.append(key)
            return {"value": "unchanged-result"}

        worker.task("backtest", subject, "new", good)
        worker.task("backtest", subject, "new", good)
        assert len(done) == 1
        completed = next(r for r in rows() if r["state"] == "completed")
        assert completed["result"]["value"] == "unchanged-result"
        assert completed["result"]["execution"]["queue_seconds"] >= 0
        assert completed["result"]["execution"]["service_seconds"] >= 0
        checks.append("new_input_runs_once_and_records_queue_service")
        worker.task("recommend", subject, "stale", good, inputs_current=lambda: False)
        assert len(done) == 1 and any(
            r["state"] == "superseded" and r["kind"] == "recommend" for r in rows()
        )
        checks.append("stale_work_never_enters_compute")
        transient = []

        def temporary(key):
            transient.append(key)
            raise TimeoutError("temporary")

        worker.task("recommend", subject, "retry", temporary)
        worker.task("recommend", subject, "retry", temporary)
        assert len(transient) == 1
        retry = next(r for r in rows() if r["state"] == "retry")
        assert retry["next_attempt_at"] > retry["started_at"]
        checks.append("transient_persistent_backoff")
        connection.execute(
            text(
                "UPDATE ops.pipeline_task SET next_attempt_at=now(),queued_at=now() "
                "WHERE task_key=:k"
            ),
            dict(k=retry["task_key"]),
        )
        worker.task("recommend", subject, "retry", good)
        assert len(done) == 2
        checks.append("retry_recovers_without_new_inputs")
    finally:
        transaction.rollback()
with engine.connect() as c:
    assert (
        c.scalar(text("SELECT count(*) FROM ops.pipeline_task WHERE subject=:s"), dict(s=subject))
        == 0
    )
engine.dispose()

engine = create_engine(cfg["database_url"], hide_parameters=True)


@event.listens_for(engine, "connect")
def readonly(conn, _):
    with conn.cursor() as c:
        c.execute("SET default_transaction_read_only=on")


queries = []


@event.listens_for(engine, "before_cursor_execute")
def count(conn, cursor, statement, parameters, context, many):
    queries.append(statement)


with engine.connect() as c:
    products = list(
        c.execute(
            text("""SELECT d.product_key,v.resolved_configuration
        FROM product.product_definition d JOIN product.deployment dep USING(product_definition_id)
        JOIN product.product_version v ON v.product_version_id=dep.deployed_product_version_id
        ORDER BY d.product_key""")
        )
    )
results = []
skipped = []
started = time.perf_counter()
snapshot = candidate_inputs(engine, unified=True)
cache = {}
for name, config in products:
    if "framework_selection" not in config:
        skipped.append(dict(product=name, reason="legacy_nonframework_configuration"))
        continue
    start = time.perf_counter()
    queries.clear()
    original = candidate_inputs(engine, unified=True, configuration=config)
    before = len(queries)
    queries.clear()
    batched = candidate_inputs(
        engine, unified=True, configuration=config, snapshot=snapshot, scope_cache=cache
    )
    after = len(queries)
    assert original == batched
    assert after <= before - 4
    results.append(
        dict(
            product=name,
            parity=True,
            original_queries=before,
            batched_queries=after,
            seconds=time.perf_counter() - start,
        )
    )
    print(json.dumps(results[-1]), flush=True)
report = dict(
    passed=True,
    task_checks=checks,
    task_writes_rolled_back=True,
    dependency_database_read_only=True,
    products=results,
    skipped=skipped,
    total_seconds=time.perf_counter() - started,
    full_product_recalculation=False,
)
(root / "reports/v0.30/p1/w5/scheduler-check.json").write_text(json.dumps(report, indent=2))
print(json.dumps(dict(passed=True, checks=len(checks), products=len(results))), flush=True)
