from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import Engine

from style_rotation.ops.idempotency import CommandIdempotencyService
from style_rotation.workspace.release_gates import (
    ReleaseGateEvidenceService,
    current_release_gates,
)


class CurrentApplicationCommandService:
    """The only command facade admitted to the current v0.23 API graph."""

    def __init__(self, engine: Engine) -> None:
        self._idempotency = CommandIdempotencyService(engine)
        self._release_evidence = ReleaseGateEvidenceService(engine)

    def idempotent(
        self,
        *,
        command_name: str,
        idempotency_key: uuid.UUID,
        request: dict[str, Any],
        operation: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        return self._idempotency.execute(
            command_name=command_name,
            idempotency_key=idempotency_key,
            request=request,
            operation=operation,
        )

    def release_gates(self) -> dict[str, Any]:
        status = self._release_evidence.current_status()
        return status.to_dict() if status is not None else current_release_gates().to_dict()
