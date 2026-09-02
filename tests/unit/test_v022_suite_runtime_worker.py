from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any, cast

from style_rotation.runtime.dag import (
    ClaimedGraphWork,
    GraphDagService,
    finalize_released_graph_run,
)
from style_rotation.runtime.suite_runtime_commands import SUITE_RUNTIME_EXECUTOR_VERSION
from style_rotation.runtime.suite_runtime_planner import (
    PROCESSING_RUNTIME_ENVIRONMENT_FINGERPRINT,
    PROCESSING_RUNTIME_EXECUTOR_VERSION,
)
from style_rotation.runtime.suite_runtime_worker import (
    _cancel_failed_batch_siblings,
    _latest_active_run,
    _lock_next_suite,
    _obsolete_active_runs,
)


class _EmptyScalars:
    def all(self) -> list[object]:
        return []

    def __iter__(self) -> Iterator[object]:
        return iter(())


class _CaptureConnection:
    sql = ""
    parameters: dict[str, object] = {}

    def scalars(self, statement: object, parameters: dict[str, object]) -> _EmptyScalars:
        self.sql = str(statement)
        self.parameters = parameters
        return _EmptyScalars()

    def scalar(self, statement: object, parameters: dict[str, object]) -> None:
        self.sql = str(statement)
        self.parameters = parameters
        return None


class _CandidateScalars:
    def __init__(self, values: list[uuid.UUID]) -> None:
        self._values = values

    def all(self) -> list[uuid.UUID]:
        return self._values


class _CandidateConnection:
    def __init__(self, values: list[uuid.UUID]) -> None:
        self._values = values
        self.locked: list[uuid.UUID] = []
        self.candidate_sql = ""

    def scalars(self, statement: object, _parameters: dict[str, object]) -> _CandidateScalars:
        self.candidate_sql = str(statement)
        return _CandidateScalars(self._values)

    def scalar(self, _statement: object, parameters: dict[str, object]) -> bool:
        suite_id = uuid.UUID(str(parameters["key"]).split(":", 1)[1])
        self.locked.append(suite_id)
        return True


class _ExecuteCapture:
    sql = ""
    parameters: dict[str, object] = {}

    def execute(self, statement: object, parameters: dict[str, object]) -> None:
        self.sql = str(statement)
        self.parameters = parameters


class _RowCount:
    rowcount = 1


class _RenewConnection:
    sql = ""
    parameters: dict[str, object] = {}

    def execute(self, statement: object, parameters: dict[str, object]) -> _RowCount:
        self.sql = str(statement)
        self.parameters = parameters
        return _RowCount()


class _Begin:
    def __init__(self, connection: _RenewConnection) -> None:
        self.connection = connection

    def __enter__(self) -> _RenewConnection:
        return self.connection

    def __exit__(self, *_args: object) -> None:
        return None


class _RenewEngine:
    def __init__(self) -> None:
        self.connection = _RenewConnection()

    def begin(self) -> _Begin:
        return _Begin(self.connection)


def test_worker_never_automatically_retries_failed_or_cancelled_suites() -> None:
    connection = _CaptureConnection()

    assert _lock_next_suite(cast(Any, connection)) is None

    assert "run.status IN ('failed','cancelled')" not in connection.sql
    assert "retry_plan" not in connection.sql
    assert "active_round.status='active'" in connection.sql
    assert "v022_result_element_diagnostic" in connection.sql
    assert connection.parameters["runtime_executor_version"] == SUITE_RUNTIME_EXECUTOR_VERSION


def test_worker_requires_legacy_element_diagnostics_only_for_legacy_plans() -> None:
    connection = _CaptureConnection()

    assert _lock_next_suite(cast(Any, connection)) is None

    assert "plan.v023_signal_materialization_artifact_id IS NULL" in connection.sql
    assert "plan.v023_factor_materialization_artifact_id IS NULL" in connection.sql
    assert (
        "AND NOT EXISTS (\n"
        "                            SELECT 1\n"
        "                              FROM experiment.v022_result_element_diagnostic"
        in connection.sql
    )


def test_latest_run_uses_the_same_native_diagnostic_completion_rule() -> None:
    connection = _CaptureConnection()

    assert _latest_active_run(cast(Any, connection), uuid.uuid4()) is None

    assert "plan.v023_signal_materialization_artifact_id IS NULL" in connection.sql
    assert "plan.v023_factor_materialization_artifact_id IS NULL" in connection.sql


def test_worker_excludes_persisted_planning_failures_before_advisory_lock() -> None:
    runnable = uuid.uuid4()
    connection = _CandidateConnection([runnable])

    selected = _lock_next_suite(cast(Any, connection))

    assert selected == runnable
    assert connection.locked == [runnable]
    assert "v023_suite_runtime_planning_failure" in connection.candidate_sql
    assert "sibling_run.status='failed'" in connection.candidate_sql
    assert "candidate_child.research_suite_id=suite.research_suite_id" in (
        connection.candidate_sql
    )


class _SiblingRunScalars:
    def __init__(self, values: tuple[uuid.UUID, ...]) -> None:
        self._values = values

    def __iter__(self) -> Iterator[uuid.UUID]:
        return iter(self._values)


class _SiblingRunConnection:
    def __init__(self, values: tuple[uuid.UUID, ...]) -> None:
        self._values = values
        self.sql = ""
        self.parameters: dict[str, object] = {}

    def scalars(
        self, statement: object, parameters: dict[str, object]
    ) -> _SiblingRunScalars:
        self.sql = str(statement)
        self.parameters = parameters
        return _SiblingRunScalars(self._values)


class _SiblingRunConnect:
    def __init__(self, connection: _SiblingRunConnection) -> None:
        self._connection = connection

    def __enter__(self) -> _SiblingRunConnection:
        return self._connection

    def __exit__(self, *_args: object) -> None:
        return None


class _SiblingRunEngine:
    def __init__(self, values: tuple[uuid.UUID, ...]) -> None:
        self.connection = _SiblingRunConnection(values)

    def connect(self) -> _SiblingRunConnect:
        return _SiblingRunConnect(self.connection)


class _CancelDag:
    def __init__(self) -> None:
        self.cancelled: list[uuid.UUID] = []

    def cancel_run(self, graph_run_id: uuid.UUID) -> None:
        self.cancelled.append(graph_run_id)


def test_failed_suite_releases_only_live_runs_from_its_exact_batch() -> None:
    failed_suite_id = uuid.uuid4()
    sibling_runs = (uuid.uuid4(), uuid.uuid4())
    engine = _SiblingRunEngine(sibling_runs)
    dag = _CancelDag()

    cancelled = _cancel_failed_batch_siblings(
        cast(Any, engine),
        dag=cast(Any, dag),
        failed_suite_id=failed_suite_id,
    )

    assert cancelled == sibling_runs
    assert dag.cancelled == list(sibling_runs)
    assert "sibling.suite_launch_batch_id" in engine.connection.sql
    assert "run.status IN ('planning','ready','running')" in engine.connection.sql
    assert engine.connection.parameters == {"failed_suite": failed_suite_id}


def test_processing_identity_is_independent_from_the_trainable_runtime_fix() -> None:
    assert PROCESSING_RUNTIME_EXECUTOR_VERSION == "v022-first-slice-runtime-24"
    assert SUITE_RUNTIME_EXECUTOR_VERSION == "v023-sparse-factor-candidate-runtime-48"
    assert (
        PROCESSING_RUNTIME_ENVIRONMENT_FINGERPRINT
        == "4e9ba5ad25cd2e06d2290dc7354bdc4197d81fd55c8b4f738226993d5a9725e8"
    )


def test_worker_never_resumes_an_active_run_from_an_obsolete_runtime() -> None:
    connection = _CaptureConnection()
    suite_id = uuid.uuid4()

    assert _latest_active_run(cast(Any, connection), suite_id) is None

    assert "JOIN experiment.v022_suite_runtime_plan plan" in connection.sql
    assert "plan.executor_version=:runtime_executor_version" in connection.sql
    assert connection.parameters == {
        "suite": suite_id,
        "runtime_executor_version": SUITE_RUNTIME_EXECUTOR_VERSION,
    }


def test_worker_identifies_only_obsolete_active_runs_for_cancellation() -> None:
    connection = _CaptureConnection()
    suite_id = uuid.uuid4()

    assert _obsolete_active_runs(cast(Any, connection), suite_id) == ()

    assert "run.status IN ('ready','running')" in connection.sql
    assert "plan.executor_version<>:runtime_executor_version" in connection.sql
    assert connection.parameters == {
        "suite": suite_id,
        "runtime_executor_version": SUITE_RUNTIME_EXECUTOR_VERSION,
    }


def test_long_trainable_work_can_renew_only_its_exact_active_fence() -> None:
    engine = _RenewEngine()
    claim = ClaimedGraphWork(uuid.uuid4(), 7, "aggregation")

    GraphDagService(cast(Any, engine)).renew(
        claim,
        worker_key="suite-worker",
        lease_seconds=3600,
    )

    assert "status='running'" in engine.connection.sql
    assert "lease_owner=:worker" in engine.connection.sql
    assert "fencing_token=:fence" in engine.connection.sql
    assert "cancel_requested_at IS NULL" in engine.connection.sql
    assert engine.connection.parameters == {
        "item": claim.graph_work_item_id,
        "worker": "suite-worker",
        "fence": 7,
        "lease": 3600,
    }


def test_released_running_run_is_closed_when_no_live_consumers_remain() -> None:
    connection = _ExecuteCapture()
    run_id = uuid.uuid4()

    finalize_released_graph_run(cast(Any, connection), run_id)

    assert "SET status='cancelled'" in connection.sql
    assert "consumer.released_at IS NULL" in connection.sql
    assert connection.parameters == {"run": run_id}
