"""MigratoryBird v0.24 Signal compilation and materialization."""

MODULE_KEY = "signal"

from style_rotation.signal.materialization import (  # noqa: E402
    SignalMaterializationError,
    SignalMaterializationResult,
    SignalMaterializationService,
    load_signal_rows,
)

__all__ = [
    "MODULE_KEY",
    "SignalMaterializationError",
    "SignalMaterializationResult",
    "SignalMaterializationService",
    "load_signal_rows",
]
