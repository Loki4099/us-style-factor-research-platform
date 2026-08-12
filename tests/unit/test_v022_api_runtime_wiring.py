from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path
from typing import Any

from style_rotation.api import app as app_module
from style_rotation.v022.dag import ClaimedGraphWork


def test_production_graph_suite_commands_wires_representative_happy_path(
    monkeypatch: Any, tmp_path: Path
) -> None:
    calls: list[tuple[str, object]] = []
    claims = iter(
        (
            ClaimedGraphWork(uuid.uuid4(), 1, "aggregation"),
            ClaimedGraphWork(uuid.uuid4(), 1, "strategy_target"),
            None,
        )
    )

    class FakeDag:
        def __init__(self, _engine: object) -> None:
            pass

        def claim(self, graph_run_id: uuid.UUID, *, worker_key: str) -> object:
            calls.append(("claim", (graph_run_id, worker_key)))
            return next(claims)

    class FakeAggregation:
        def __init__(self, _engine: object, **_kwargs: object) -> None:
            pass

        def execute(self, **kwargs: object) -> None:
            calls.append(("aggregation", kwargs["claim"]))

    class FakeTyped:
        def __init__(self, _engine: object, **_kwargs: object) -> None:
            pass

        def execute_claim(self, **kwargs: object) -> None:
            calls.append(("typed", kwargs["claim"]))

    class FakeService:
        def __init__(self, _engine: object, **kwargs: object) -> None:
            self.materialize_sources = kwargs["materialize_sources"]
            self.execute_runtime = kwargs["execute_runtime"]

    monkeypatch.setattr(app_module, "GraphDagService", FakeDag)
    monkeypatch.setattr(app_module, "AggregationWorkExecutor", FakeAggregation)
    monkeypatch.setattr(app_module, "TypedSuiteWorkExecutor", FakeTyped)
    monkeypatch.setattr(
        app_module, "RepresentativePortfolioMarketInputLoader", lambda _engine: object()
    )
    monkeypatch.setattr(app_module, "SuiteRuntimeCommandService", FakeService)
    monkeypatch.setattr(app_module, "GraphSuiteCommandsAdapter", lambda service: service)
    monkeypatch.setattr(
        app_module,
        "materialize_representative_processing",
        lambda _engine, **kwargs: calls.append(("materialize", kwargs)),
    )

    service = app_module._production_graph_suite_commands(
        object(), payload_directory=tmp_path
    )
    graph_id = uuid.uuid4()
    graph_run_id = uuid.uuid4()
    service.materialize_sources(
        graph_id,
        {"start": "2024-01-02", "end": "2024-12-31"},
        "executor-1",
        "a" * 64,
        "researcher",
    )
    service.execute_runtime(graph_run_id)

    materialize = dict(calls)["materialize"]
    assert materialize["compiled_research_graph_id"] == graph_id
    assert materialize["requested_start"] == date(2024, 1, 2)
    assert materialize["requested_end"] == date(2024, 12, 31)
    assert [name for name, _value in calls].count("aggregation") == 1
    assert [name for name, _value in calls].count("typed") == 1
