from __future__ import annotations

import uuid
from typing import Any, cast

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.v022.suite_runtime_commands import (
    BACK_ADJUSTED_RESEARCH_SEMANTICS,
    SuiteRuntimeCommandService,
    SuiteRuntimeSubmission,
    _public_status,
)


class _ConnectionContext:
    def __enter__(self) -> object:
        return object()

    def __exit__(self, *_args: object) -> None:
        return None


class _Engine:
    def connect(self) -> _ConnectionContext:
        return _ConnectionContext()


def test_public_submit_graph_uses_server_owned_runtime_identity(monkeypatch: Any) -> None:
    graph_id = uuid.uuid4()
    submission_key = uuid.uuid4()
    captured: list[object] = []
    expected = SuiteRuntimeSubmission(
        uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), "ready", False
    )
    service = SuiteRuntimeCommandService.__new__(SuiteRuntimeCommandService)
    service._engine = cast(Any, _Engine())

    monkeypatch.setattr(
        "style_rotation.v022.suite_runtime_commands._default_requested_range",
        lambda _connection, _graph: {
            "start": "2020-01-01",
            "end": "2025-12-31",
        },
    )

    def submit_command(command: object) -> SuiteRuntimeSubmission:
        captured.append(command)
        return expected

    monkeypatch.setattr(service, "submit_command", submit_command)

    result = service.submit_graph(
        compiled_research_graph_id=graph_id,
        submission_key=submission_key,
        requested_by="researcher",
    )

    command = cast(Any, captured[0])
    assert result == expected
    assert command.compiled_research_graph_id == graph_id
    assert command.submission_key == submission_key
    assert command.requested_range == {
        "start": "2020-01-01",
        "end": "2025-12-31",
    }
    assert command.executor_version == "v022-first-slice-runtime-1"
    assert command.environment_fingerprint == sha256_hexdigest(
        {
            "contract_version": "v0.22.0",
            "runtime": "v022-first-slice-runtime-1",
        }
    )
    assert _public_status("ready", {"strategy_target": 1}) == "targeting"
    assert _public_status("ready", {"portfolio_cell": 1}) == "evaluating"
    assert _public_status("completed", {}) == "completed"


def test_suite_runtime_uses_back_adjusted_product_warning_semantics() -> None:
    assert BACK_ADJUSTED_RESEARCH_SEMANTICS == {
        "price_basis": "back_adjusted",
        "known_at_rule": "xnys_session_close_at_utc",
        "product_warning_required": True,
    }
    assert "evidence_mode" not in BACK_ADJUSTED_RESEARCH_SEMANTICS
    assert "historical_pit_claimed" not in BACK_ADJUSTED_RESEARCH_SEMANTICS
