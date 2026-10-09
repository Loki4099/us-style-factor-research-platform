"""Two real processes; private tables copied structurally, no current heads changed."""

import json
import multiprocessing
import os
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace as N

import pytest
from sqlalchemy import create_engine, text

from style_rotation.data.baseline import RevisionInput, V024BaselineRepository

pytestmark = pytest.mark.integration


def publish_process(url, schema, manifest, inputs, barrier, queue):
    engine = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 5})
    proxy = engine.execution_options(schema_translate_map={"data": schema, "lineage": schema})
    try:
        barrier.wait(timeout=15)
        revision = V024BaselineRepository(proxy).publish_dataset_revision(
            manifest, knowledge_cutoff_at=datetime.now(UTC), inputs=inputs
        )
        queue.put(("ok", str(revision)))
    except Exception as error:
        queue.put(("error", type(error).__name__))
    finally:
        engine.dispose()


@pytest.fixture
def isolated():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("explicit database development checks disabled")
    url = json.loads(Path("deployment/v030-runtime.json").read_bytes())["database_url"]
    engine = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 5})
    schema = "repair_test_" + uuid.uuid4().hex
    try:
        with engine.begin() as c:
            c.execute(text("CREATE SCHEMA " + schema))
            for name in (
                "dataset_definition",
                "dataset_revision",
                "dataset_revision_partition",
                "dataset_revision_input",
                "dataset_quality_assessment",
                "factor_series",
                "factor_series_revision",
                "factor_series_revision_input",
                "factor_series_head",
            ):
                c.execute(text(f"CREATE TABLE {schema}.{name} (LIKE data.{name} INCLUDING ALL)"))
            c.execute(text(f"CREATE TABLE {schema}.artifact (LIKE lineage.artifact INCLUDING ALL)"))
            c.execute(
                text(
                    f"INSERT INTO {schema}.dataset_definition SELECT * FROM data.dataset_definition"
                )
            )
            parent = dict(
                c.execute(
                    text(
                        "SELECT * FROM data.dataset_revision WHERE "
                        "dataset_key='market_daily_bar' LIMIT 1"
                    )
                )
                .mappings()
                .one()
            )
            c.execute(
                text(
                    f"INSERT INTO {schema}.dataset_revision "
                    "SELECT * FROM data.dataset_revision WHERE dataset_revision_id=:id"
                ),
                {"id": parent["dataset_revision_id"]},
            )
            definition = dict(
                c.execute(
                    text(
                        "SELECT * FROM data.dataset_definition WHERE dataset_key='market_daily_bar'"
                    )
                )
                .mappings()
                .one()
            )
        fp, day = uuid.uuid4().hex * 2, date(2026, 1, 1)
        part = N(
            partition_key="probe",
            payload_hash=fp,
            relative_object_path="probe",
            byte_count=1,
            row_count=1,
            coverage_start=day,
            coverage_end=day,
            subject_keys=(),
            source_fingerprints_by_subject={},
        )
        manifest = N(
            dataset_key="market_daily_bar",
            revision_fingerprint=fp,
            parent_revision_fingerprint=None,
            subject_identity=definition["subject_identity"],
            time_axis=definition["time_axis"],
            availability_axis=definition["availability_axis"],
            schema_version="probe.v1",
            schema_fingerprint=fp,
            cleaning_version_fingerprint=fp,
            generation_fingerprint=fp,
            coverage_start=day,
            coverage_end=day,
            row_count=1,
            partitions=(part,),
        )
        inputs = (
            RevisionInput(
                "dataset_revision",
                parent["dataset_revision_id"],
                parent["revision_fingerprint"],
                "probe",
                0,
            ),
        )
        yield url, engine, schema, manifest, inputs
    finally:
        with engine.begin() as c:
            c.execute(text("DROP SCHEMA IF EXISTS " + schema + " CASCADE"))
        engine.dispose()


def test_two_processes_publish_once_and_reject_real_drift(isolated):
    url, engine, schema, manifest, inputs = isolated
    ctx = multiprocessing.get_context("spawn")
    barrier, queue = ctx.Barrier(2), ctx.Queue()
    processes = [
        ctx.Process(target=publish_process, args=(url, schema, manifest, inputs, barrier, queue))
        for _ in range(2)
    ]
    try:
        for process in processes:
            process.start()
        results = [queue.get(timeout=40) for _ in processes]
        for process in processes:
            process.join(timeout=10)
        assert all(p.exitcode == 0 for p in processes)
        assert all(r[0] == "ok" for r in results), results
        assert results[0] == results[1]
        with engine.connect() as c:
            assert c.scalar(text(f"SELECT count(*) FROM {schema}.artifact")) == 1
        repo = V024BaselineRepository(
            engine.execution_options(schema_translate_map={"data": schema, "lineage": schema})
        )
        changed = N(**{**vars(manifest), "row_count": 2})
        with pytest.raises(ValueError, match="identity_collision"):
            repo.publish_dataset_revision(
                changed, knowledge_cutoff_at=datetime.now(UTC), inputs=inputs
            )
        with pytest.raises(ValueError, match="lineage_collision"):
            repo.publish_dataset_revision(
                manifest,
                knowledge_cutoff_at=datetime.now(UTC),
                inputs=(replace(inputs[0], role="different"),),
            )
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
            process.join(timeout=10)
        queue.close()


def test_publication_failure_rolls_back_and_retry_succeeds(isolated, monkeypatch):
    _, engine, schema, manifest, inputs = isolated
    from sqlalchemy import event

    proxy = engine.execution_options(schema_translate_map={"data": schema, "lineage": schema})

    def fail(conn, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT") and ".dataset_revision_partition" in statement:
            raise RuntimeError("injected_publication_failure")

    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError, match="injected"):
            V024BaselineRepository(proxy).publish_dataset_revision(
                manifest, knowledge_cutoff_at=datetime.now(UTC), inputs=inputs
            )
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    with engine.connect() as c:
        assert c.scalar(text(f"SELECT count(*) FROM {schema}.artifact")) == 0
    assert V024BaselineRepository(proxy).publish_dataset_revision(
        manifest, knowledge_cutoff_at=datetime.now(UTC), inputs=inputs
    )


def series_process(url, schema, root, revision, barrier, queue):
    from style_rotation.factor.series import PostgresFactorSeriesRepository

    engine = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 5})
    try:
        barrier.wait(timeout=15)
        generation = PostgresFactorSeriesRepository(
            engine.execution_options(schema_translate_map={"data": schema}), factor_root=Path(root)
        ).publish_and_activate(revision, activation_channel="repair_probe")
        queue.put(("ok", generation))
    except Exception as error:
        queue.put(("error", type(error).__name__))
    finally:
        engine.dispose()


def test_two_processes_first_series_and_head(isolated, tmp_path):
    from style_rotation.factor.series import (
        FactorDependency,
        FactorSeriesIdentity,
        FactorSeriesRevision,
    )

    url, engine, schema, manifest, inputs = isolated
    identity = FactorSeriesIdentity.build(
        usage_profile="research_backtest",
        universe_definition_id=uuid.uuid4(),
        factor_definition_id="core.total_return.w5",
        factor_definition_semantic_fingerprint="a" * 64,
    )
    revision = FactorSeriesRevision(
        uuid.uuid4(),
        identity,
        None,
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        uuid.uuid4(),
        (FactorDependency("market", inputs[0].input_id, inputs[0].input_fingerprint),),
        manifest.coverage_start,
        manifest.coverage_end,
        ("b" * 64,),
        "c" * 64,
        "d" * 64,
        "e" * 64,
        tmp_path / "manifest.json",
    )
    ctx = multiprocessing.get_context("spawn")
    barrier, queue = ctx.Barrier(2), ctx.Queue()
    processes = [
        ctx.Process(
            target=series_process, args=(url, schema, str(tmp_path), revision, barrier, queue)
        )
        for _ in range(2)
    ]
    try:
        for process in processes:
            process.start()
        results = [queue.get(timeout=40) for _ in processes]
        for process in processes:
            process.join(timeout=10)
        assert results == [("ok", 1), ("ok", 1)], results
        with engine.connect() as c:
            assert c.scalar(text(f"SELECT count(*) FROM {schema}.factor_series_head")) == 1
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
            process.join(timeout=10)
        queue.close()


def lease_process(url, key, ready):
    import time

    from style_rotation.persistence.publication_lock import build_lease

    engine = create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 5})
    with build_lease(engine, key):
        ready.set()
        time.sleep(30)


def test_process_exit_releases_lease_and_many_keys_use_one_connection(isolated):
    from style_rotation.persistence.publication_lock import build_leases, lock_key

    url, engine, _, _, _ = isolated
    ctx = multiprocessing.get_context("spawn")
    key = "repair-lease:" + uuid.uuid4().hex
    ready = ctx.Event()
    process = ctx.Process(target=lease_process, args=(url, key, ready))
    process.start()
    try:
        assert ready.wait(15)
        with engine.connect() as c:
            assert not c.scalar(text("SELECT pg_try_advisory_lock(:key)"), dict(key=lock_key(key)))
    finally:
        process.terminate()
        process.join(timeout=10)
    limited = create_engine(url, hide_parameters=True, pool_size=1, max_overflow=0, pool_timeout=1)
    try:
        with build_leases(limited, [key] + [key + str(i) for i in range(40)], timeout=5):
            pass
        with pytest.raises(RuntimeError, match="injected"), build_leases(limited, [key], timeout=5):
            raise RuntimeError("injected")
        with build_leases(engine, [key], timeout=5):
            pass
    finally:
        limited.dispose()


def test_quality_publication_reuses_exact_identity_rejects_drift(isolated):
    from style_rotation.data.baseline import DatasetAssessment

    _, engine, schema, _, inputs = isolated
    repo = V024BaselineRepository(engine.execution_options(schema_translate_map={"data": schema}))
    assessment = DatasetAssessment(
        uuid.uuid4(),
        inputs[0].input_id,
        "research_backtest",
        "repair_probe",
        "f" * 64,
        "passed",
        0,
        {},
        {},
        datetime.now(UTC),
    )
    first = repo.record_dataset_assessment(assessment)
    assert repo.record_dataset_assessment(assessment) == first
    with pytest.raises(ValueError, match="quality_identity_collision"):
        repo.record_dataset_assessment(replace(assessment, policy_key="different"))
