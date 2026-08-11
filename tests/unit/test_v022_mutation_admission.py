from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from style_rotation.api.actor_context import TrustedLocalActorContext
from style_rotation.api.app import create_app
from style_rotation.v022.mutation_admission import (
    MutationAdmissionDecision,
    MutationAdmissionDenied,
    MutationScope,
    decide_mutation_admission,
)


def test_mutation_admission_matrix_matches_cutover_contract() -> None:
    assert decide_mutation_admission("hidden", "v021_research").allowed is True
    assert decide_mutation_admission("shadow", "v021_research").allowed is True
    assert decide_mutation_admission("explicit_eligible", "v022_research").allowed is True
    assert decide_mutation_admission("default", "v022_research").allowed is True
    retired = decide_mutation_admission("default", "v021_research")
    assert retired.allowed is False
    assert retired.reason_code == "v021_research_creation_retired"
    hidden = decide_mutation_admission("hidden", "v022_research")
    assert hidden.allowed is False
    assert hidden.reason_code == "v022_explicit_creation_not_enabled"
    for scope in (
        "v021_research",
        "v022_research",
        "product_operations",
        "suite_cancellation",
    ):
        blocked = decide_mutation_admission("maintenance_read_only", scope)
        assert blocked.allowed is False
        assert blocked.reason_code == "release_maintenance_read_only"
    assert (
        decide_mutation_admission("maintenance_read_only", "historical_export").allowed
        is True
    )


class _Reader:
    def database_revision(self) -> str:
        return "20260812_73_v022_recovery"


class _Admission:
    def __init__(self, state: str) -> None:
        self.state = state
        self.calls: list[MutationScope] = []

    def require(self, scope: MutationScope) -> MutationAdmissionDecision:
        self.calls.append(scope)
        decision = decide_mutation_admission(self.state, scope)  # type: ignore[arg-type]
        if not decision.allowed:
            raise MutationAdmissionDenied(decision)
        return decision


class _Commands:
    def __init__(self, *, replay: bool) -> None:
        self.replay = replay
        self.save_calls = 0
        self.cached = {
            "research_draft_id": uuid.uuid4(),
            "researcher_id": "local",
            "draft_key": "default",
            "name": "Frozen v0.21 draft",
            "revision": 1,
            "selection": _selection(),
            "last_compiled_artifact_id": None,
        }

    def idempotent(
        self,
        *,
        command_name: str,
        idempotency_key: uuid.UUID,
        request: dict[str, Any],
        operation: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        del command_name, idempotency_key, request
        return self.cached if self.replay else operation()

    def save_workspace_draft(self, **_kwargs: object) -> dict[str, Any]:
        self.save_calls += 1
        return self.cached


def _selection() -> dict[str, object]:
    return {
        "frequency": "weekly",
        "asset_security_ids": [],
        "asset_data_inputs": {},
        "factor_variant_keys": ["total_return__w120"],
        "signal_version_keys": ["return_continuation__total_return__w120"],
        "model_preset_keys": ["single_signal__identity_v1"],
        "model_target_keys": ["cross_sectional_relative_return__h5"],
        "strategy_preset_keys": ["multi_etf_top_k__k2__none__none__none"],
    }


def _save_request() -> dict[str, object]:
    return {
        "idempotency_key": str(uuid.uuid4()),
        "researcher_id": "local",
        "draft_key": "default",
        "name": "Frozen v0.21 draft",
        "expected_revision": None,
        "selection": _selection(),
    }


def test_api_guard_blocks_new_write_but_preserves_exact_idempotency_replay() -> None:
    admission = _Admission("default")
    commands = _Commands(replay=False)
    client = TestClient(
        create_app(
            _Reader(),
            commands=commands,  # type: ignore[arg-type]
            mutation_admission=admission,  # type: ignore[arg-type]
        )
    )
    blocked = client.put(
        "/api/v2/workspace/drafts/local/default", json=_save_request()
    )
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "mutation_admission_blocked"
    assert blocked.json()["details"] == {
        "scope": "v021_research",
        "release_state": "default",
        "reason_code": "v021_research_creation_retired",
    }
    assert commands.save_calls == 0

    replay_admission = _Admission("default")
    replay_commands = _Commands(replay=True)
    replay_client = TestClient(
        create_app(
            _Reader(),
            commands=replay_commands,  # type: ignore[arg-type]
            mutation_admission=replay_admission,  # type: ignore[arg-type]
        )
    )
    replay = replay_client.put(
        "/api/v2/workspace/drafts/local/default", json=_save_request()
    )
    assert replay.status_code == 200
    assert replay.json()["revision"] == 1
    assert replay_admission.calls == []
    assert replay_commands.save_calls == 0


def test_maintenance_blocks_persistent_graph_preview_but_allows_pure_preview() -> None:
    admission = _Admission("maintenance_read_only")
    client = TestClient(
        create_app(
            _Reader(),
            graph_drafts=object(),  # type: ignore[arg-type]
            mutation_admission=admission,  # type: ignore[arg-type]
        )
    )
    blocked = client.post(
        f"/api/v2/workspace/graph-drafts/{uuid.uuid4()}/change-previews",
        json={
            "expected_revision": 1,
            "actor_key": "local",
            "feature_key": "return_continuation__w120",
            "stage_no": 3,
        },
    )
    assert blocked.status_code == 423
    assert blocked.json()["details"]["reason_code"] == "release_maintenance_read_only"

    pure = client.post("/api/v2/workspace/graph-preview", json={})
    assert pure.status_code == 200


def test_api_actor_comes_from_server_context_and_rejects_spoofed_claim() -> None:
    admission = _Admission("explicit_eligible")
    actor_context = TrustedLocalActorContext(actor_key="local", operator_enabled=False)
    client = TestClient(
        create_app(
            _Reader(),
            graph_drafts=object(),  # type: ignore[arg-type]
            mutation_admission=admission,  # type: ignore[arg-type]
            actor_context=actor_context,
        )
    )
    session = client.get("/api/v2/session")
    assert session.status_code == 200
    assert session.json()["actor_key"] == "local"
    assert session.json()["roles"] == ["researcher"]
    assert session.json()["authentication_source"] == (
        "trusted_local_server_configuration"
    )

    spoofed = client.post(
        "/api/v2/workspace/graph-drafts",
        json={
            "researcher_key": "another-user",
            "draft_key": "spoofed",
            "name": "must not reach service",
            "idempotency_key": str(uuid.uuid4()),
        },
    )
    assert spoofed.status_code == 403
    assert spoofed.json()["code"] == "actor_claim_mismatch"
    assert spoofed.json()["details"] == {"authenticated_actor": "local"}
    assert admission.calls == []
