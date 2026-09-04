from __future__ import annotations

from typing import Any


class RuntimeContractError(ValueError):
    """A deterministic v0.24 request violates its frozen runtime contract."""

    def __init__(
        self,
        reason_code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        if not reason_code.strip():
            raise ValueError("Runtime failure reason_code must be nonblank")
        self.reason_code = reason_code
        self.details = details or {}
        super().__init__(f"{reason_code}: {message}")


class RuntimeDataError(RuntimeError):
    """Exact v0.24 runtime data cannot support an honest deterministic output."""

    def __init__(
        self,
        reason_code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        if not reason_code.strip():
            raise ValueError("Runtime failure reason_code must be nonblank")
        self.reason_code = reason_code
        self.details = details or {}
        super().__init__(f"{reason_code}: {message}")
