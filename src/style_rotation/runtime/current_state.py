from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

CurrentRuntimeMode = Literal[
    "active",
    "maintenance_read_only",
]


@dataclass(frozen=True, slots=True)
class CurrentRuntimeStatus:
    """Version-neutral operational state for the one active application runtime."""

    mode: CurrentRuntimeMode

    @property
    def maintenance_read_only(self) -> bool:
        return self.mode == "maintenance_read_only"

    @property
    def read_only(self) -> bool:
        return self.mode != "active"

    @property
    def research_editing_allowed(self) -> bool:
        return self.mode == "active"

    @property
    def product_operations_allowed(self) -> bool:
        return self.mode == "active"

    @property
    def reason_codes(self) -> tuple[str, ...]:
        if self.maintenance_read_only:
            return ("current_runtime_maintenance_read_only",)
        return ()


class CurrentRuntimeState(Protocol):
    def current(self) -> CurrentRuntimeStatus: ...


class ConfiguredCurrentRuntimeState:
    """Operational state for the one current application runtime.

    The active v0.24 process admits research and Product mutations; maintenance
    mode closes both boundaries together.
    """

    def __init__(
        self,
        *,
        mode: CurrentRuntimeMode = "active",
        maintenance_read_only: bool = False,
    ) -> None:
        self._status = CurrentRuntimeStatus(
            "maintenance_read_only" if maintenance_read_only else mode
        )

    def current(self) -> CurrentRuntimeStatus:
        return self._status
