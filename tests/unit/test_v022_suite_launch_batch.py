from __future__ import annotations

import importlib.util
import inspect
import uuid
from pathlib import Path
from typing import Any, cast

import pytest

from style_rotation.runtime.suite_launch_batch import (
    SuiteLaunchBatchRequest,
    SuiteLaunchBatchService,
    _batch_status,
    _normalize_frequencies,
    _require_rankable_frequency_graph,
)


class _OneResult:
    def __init__(self, row: dict[str, object]) -> None:
        self._row = row

    def mappings(self) -> _OneResult:
        return self

    def one(self) -> dict[str, object]:
        return self._row


class _RerunConnection:
    def __init__(self, source: dict[str, object]) -> None:
        self.source = source

    def __enter__(self) -> _RerunConnection:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def scalar(self, _statement: object, _parameters: dict[str, object]) -> bool:
        return False

    def execute(self, _statement: object, _parameters: dict[str, object]) -> _OneResult:
        return _OneResult(self.source)


class _RerunEngine:
    def __init__(self, source: dict[str, object]) -> None:
        self.connection = _RerunConnection(source)

    def connect(self) -> _RerunConnection:
        return self.connection


class _RerunDrafts:
    def __init__(self, graph_draft_id: uuid.UUID) -> None:
        self.graph_draft_id = graph_draft_id
        self.clone_request: dict[str, object] | None = None

    def clone_revision(self, graph_draft_id: uuid.UUID, **request: object) -> Any:
        self.clone_request = {"graph_draft_id": graph_draft_id, **request}
        self.graph_draft_id = uuid.UUID("44444444-4444-4444-8444-444444444444")
        return type(
            "Snapshot", (), {"graph_draft_id": self.graph_draft_id, "revision": 1}
        )()

    def compile(self, graph_draft_id: uuid.UUID, **_request: object) -> Any:
        assert graph_draft_id == self.graph_draft_id
        return type(
            "Compile",
            (),
            {"compiled_research_graph_id": uuid.UUID("33333333-3333-4333-8333-333333333333")},
        )()


def test_terminal_batch_rerun_clones_exact_revision_without_resetting_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_draft_id = uuid.UUID("22222222-2222-4222-8222-222222222222")
    engine = _RerunEngine(
        {
            "actor_key": "researcher",
            "source_graph_draft_id": source_draft_id,
            "source_graph_draft_revision": 8,
            "requested_frequencies": ["weekly", "monthly"],
            "suite_mode": "exploratory",
        }
    )
    drafts = _RerunDrafts(source_draft_id)
    service = SuiteLaunchBatchService(
        cast(Any, engine), graph_drafts=cast(Any, drafts), graph_suites=cast(Any, object())
    )
    old_batch_id = uuid.uuid4()
    monkeypatch.setattr(
        service,
        "_document",
        lambda batch_id, *, reused: {
            "suite_launch_batch_id": batch_id,
            "status": "failed",
            "reused": reused,
        },
    )
    submitted: list[object] = []
    monkeypatch.setattr(
        service,
        "submit",
        lambda request: submitted.append(request) or {"status": "submitted"},
    )

    result = service.rerun_terminal(
        old_batch_id,
        actor_key="researcher",
        idempotency_key=uuid.uuid4(),
    )

    assert result == {"status": "submitted"}
    assert drafts.clone_request is not None
    assert drafts.clone_request["source_revision"] == 8
    assert len(submitted) == 1
    request = cast(SuiteLaunchBatchRequest, submitted[0])
    assert request.source_graph_draft_id == drafts.graph_draft_id
    assert request.source_graph_draft_revision == 1
    assert request.frequencies == ("weekly", "monthly")


def test_launch_batch_normalizes_frequency_order_and_rejects_empty() -> None:
    assert _normalize_frequencies(("monthly", "weekly")) == ("weekly", "monthly")
    assert _normalize_frequencies(("weekly", "weekly")) == ("weekly",)
    with pytest.raises(ValueError):
        _normalize_frequencies(())


def test_current_batch_history_is_scoped_to_the_active_exact_round() -> None:
    source = inspect.getsource(SuiteLaunchBatchService.list_current)

    assert "research_round.status='active'" in source
    assert "root_draft.draft_key=:draft_key" in source


def test_launch_batch_status_preserves_partial_and_terminal_states() -> None:
    assert _batch_status([]) == "planning"
    assert _batch_status([{"status": "planning"}]) == "planning"
    assert _batch_status([{"status": "not_started"}, {"status": "not_started"}]) == ("submitted")
    assert _batch_status([{"status": "completed"}, {"status": "running"}]) == "running"
    assert _batch_status([{"status": "completed"}, {"status": "completed"}]) == ("completed")
    assert _batch_status([{"status": "completed"}, {"status": "failed"}]) == "failed"


class _Rows:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def mappings(self) -> _Rows:
        return self

    def all(self) -> list[dict[str, object]]:
        return self._rows


class _AdmissionConnection:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.rows = rows
        self.sql = ""
        self.parameters: dict[str, object] = {}

    def execute(self, statement: object, parameters: dict[str, object]) -> _Rows:
        self.sql = str(statement)
        self.parameters = parameters
        return _Rows(self.rows)


def test_launch_batch_requires_exact_published_runtime_and_gate() -> None:
    graph_id = uuid.uuid4()
    connection = _AdmissionConnection(
        [
            {
                "frequency": "weekly",
                "graph_status": "published",
                "evaluation_cohort_version_id": uuid.uuid4(),
                "cohort_status": "published",
                "runtime_status": "published",
                "gate_status": "published",
            }
        ]
    )

    _require_rankable_frequency_graph(
        cast(Any, connection),
        compiled_research_graph_id=graph_id,
        frequency="weekly",
    )

    assert connection.parameters == {"graph": graph_id}
    assert "v022_evaluation_cohort_runtime_contract" in connection.sql
    assert "v022_dataset_gate_assessment" in connection.sql
    assert "gate.dataset_publication_id=cohort.dataset_publication_id" in connection.sql
    assert "sp500_free_research_2007_2026_" not in connection.sql
    assert "risk_input.dataset_publication_id" in connection.sql
    assert "context.asset_context_class='etf'" in connection.sql
    assert "registry_gate.depends_on_artifact_id IS NOT NULL" in connection.sql
    assert "registry_runtime" not in connection.sql


def test_launch_batch_cannot_fall_back_to_a_stock_cohort_for_etf_context() -> None:
    connection = _AdmissionConnection([])

    with pytest.raises(ValueError, match="no exact rankable Evaluation Cohort"):
        _require_rankable_frequency_graph(
            cast(Any, connection),
            compiled_research_graph_id=uuid.uuid4(),
            frequency="weekly",
        )

    assert "context.asset_context_class='etf'" in connection.sql
    assert "cohort.dataset_publication_id=" in connection.sql
    assert "risk_input.dataset_publication_id" in connection.sql


def test_launch_batch_rejects_half_published_cohort() -> None:
    connection = _AdmissionConnection(
        [
            {
                "frequency": "monthly",
                "graph_status": "published",
                "evaluation_cohort_version_id": uuid.uuid4(),
                "cohort_status": "published",
                "runtime_status": "draft",
                "gate_status": "published",
            }
        ]
    )

    with pytest.raises(ValueError, match="runtime/Gate"):
        _require_rankable_frequency_graph(
            cast(Any, connection),
            compiled_research_graph_id=uuid.uuid4(),
            frequency="monthly",
        )


def test_launch_batch_migration_is_append_only_and_downgrade_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = Path("migrations/versions/20260818_120_v022_launch_batch.py")
    spec = importlib.util.spec_from_file_location("v022_launch_batch_migration", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    statements: list[str] = []
    monkeypatch.setattr(module.op, "execute", statements.append)

    module.upgrade()
    upgrade_sql = "\n".join(statements)
    assert module.revision == "20260818_120_v022_launch_batch"
    assert module.down_revision == "20260818_119_v022_restore_root"
    assert "CREATE TABLE experiment.v022_suite_launch_batch" in upgrade_sql
    assert "PRIMARY KEY (suite_launch_batch_id,frequency)" in upgrade_sql
    assert "Suite Launch Batch child identity is immutable" in upgrade_sql
    assert "Suite Launch Batch identity is append-only" in upgrade_sql

    statements.clear()
    module.downgrade()
    downgrade_sql = "\n".join(statements)
    assert "Cannot downgrade nonempty v0.22 Suite Launch Batch identities" in downgrade_sql
