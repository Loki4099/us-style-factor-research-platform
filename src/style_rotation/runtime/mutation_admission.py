from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import Engine

from style_rotation.runtime.current_state import (
    ConfiguredCurrentRuntimeState,
    CurrentRuntimeMode,
    CurrentRuntimeState,
)
from style_rotation.runtime.release_control import ReleaseControlService, ReleaseState

MutationScope = Literal[
    "current_research",
    "current_product",
    "v021_research",
    "v022_research",
    "product_operations",
    "suite_cancellation",
    "historical_export",
]


@dataclass(frozen=True, slots=True)
class MutationAdmissionDecision:
    scope: MutationScope
    runtime_mode: CurrentRuntimeMode | ReleaseState
    allowed: bool
    reason_code: str | None

    @property
    def release_state(self) -> CurrentRuntimeMode | ReleaseState:
        """Compatibility accessor for archived callers during current convergence."""

        return self.runtime_mode


class MutationAdmissionDenied(RuntimeError):
    def __init__(self, decision: MutationAdmissionDecision) -> None:
        self.decision = decision
        super().__init__(
            f"Mutation scope {decision.scope} is blocked in current runtime mode "
            f"{decision.runtime_mode}: {decision.reason_code}"
        )


def decide_mutation_admission(
    runtime_mode: CurrentRuntimeMode | ReleaseState, scope: MutationScope
) -> MutationAdmissionDecision:
    if scope == "historical_export":
        return MutationAdmissionDecision(scope, runtime_mode, True, None)
    if runtime_mode == "maintenance_read_only":
        return MutationAdmissionDecision(
            scope, runtime_mode, False, "current_runtime_maintenance_read_only"
        )
    # Retain the archived cutover matrix only for legacy callers while they are
    # removed. Current scopes are allowed in every non-maintenance mode.
    if scope == "v022_research" and runtime_mode not in {
        "explicit_eligible",
        "default",
    }:
        return MutationAdmissionDecision(
            scope, runtime_mode, False, "v022_explicit_creation_not_enabled"
        )
    if scope == "v021_research" and runtime_mode == "default":
        return MutationAdmissionDecision(
            scope, runtime_mode, False, "v021_research_creation_retired"
        )
    return MutationAdmissionDecision(scope, runtime_mode, True, None)


class MutationAdmissionService:
    """Admission for the one current runtime, with a temporary legacy adapter."""

    def __init__(
        self,
        engine: Engine | None = None,
        *,
        current_state: CurrentRuntimeState | None = None,
        release_control: ReleaseControlService | None = None,
    ) -> None:
        del engine
        self._current_state = current_state or ConfiguredCurrentRuntimeState()
        self._legacy_release = release_control

    def decide(self, scope: MutationScope) -> MutationAdmissionDecision:
        if scope in {"v021_research", "v022_research"} and self._legacy_release:
            mode: CurrentRuntimeMode | ReleaseState = self._legacy_release.current().state
        else:
            mode = self._current_state.current().mode
        return decide_mutation_admission(mode, scope)

    def require(self, scope: MutationScope) -> MutationAdmissionDecision:
        decision = self.decide(scope)
        if not decision.allowed:
            raise MutationAdmissionDenied(decision)
        return decision
