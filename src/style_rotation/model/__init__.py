"""MigratoryBird v0.24 frequency-neutral Model runtime."""

MODULE_KEY = "model"

from style_rotation.model.runtime import (  # noqa: E402
    ModelRunRequest,
    ModelRuntime,
    ModelRuntimeError,
    ModelRuntimeResult,
    ModelStateSummary,
)

__all__ = [
    "MODULE_KEY",
    "ModelRunRequest",
    "ModelRuntime",
    "ModelRuntimeError",
    "ModelRuntimeResult",
    "ModelStateSummary",
]
