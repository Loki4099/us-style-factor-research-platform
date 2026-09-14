from __future__ import annotations

import re
import uuid
from collections.abc import Mapping

from fastapi import Request
from fastapi.responses import JSONResponse

from style_rotation.api.schemas import ApiError

REQUEST_ID_HEADER = "X-Request-ID"
_PUBLIC_CODE = re.compile(r"^[a-z][a-z0-9_]{1,99}$")
_INTERNAL_DIAGNOSTIC_MARKERS = ("Traceback", 'File "', "/src/")
_WINDOWS_PATH = re.compile(r"[A-Za-z]:\\")

_STATUS_CODES = {
    400: "invalid_request",
    401: "authentication_required",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    422: "invalid_request",
    423: "maintenance_read_only",
    429: "rate_limited",
    500: "internal_error",
    503: "service_unavailable",
}

_PUBLIC_MESSAGES = {
    "actor_role_denied": "The authenticated actor is not allowed to perform this operation.",
    "api_route_not_found": "The requested API route does not exist.",
    "asset_pool_catalog_unavailable": "The current Asset Pool catalog is unavailable.",
    "authentication_required": "Authentication is required.",
    "conflict": "The request conflicts with current server state.",
    "experiment_compiler_unavailable": "The experiment compiler is unavailable.",
    "experiment_draft_invalid": "The experiment draft is invalid.",
    "experiment_runtime_conflict": "The experiment operation conflicts with current state.",
    "experiment_task_runtime_unavailable": "The experiment task runtime is unavailable.",
    "experiment_window_choice_stale": "The selected experiment window is stale.",
    "forbidden": "The authenticated actor is not allowed to perform this operation.",
    "internal_error": "The server could not complete the request.",
    "invalid_request": "The request is invalid.",
    "maintenance_read_only": "Research mutations are disabled during maintenance.",
    "method_not_allowed": "The requested HTTP method is not allowed.",
    "not_found": "The requested resource was not found.",
    "production_refresh_source_unavailable": (
        "A required market data source is temporarily unavailable. "
        "Retry after connectivity recovers; existing recommendations are unchanged."
    ),
    "rate_limited": "The request rate limit was exceeded.",
    "service_unavailable": "The requested service is unavailable.",
    "static_resource_not_found": "The requested static resource does not exist.",
}


def request_id(request: Request) -> str:
    value = getattr(request.state, "request_id", None)
    if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{32}", value) is None:
        value = uuid.uuid4().hex
        request.state.request_id = value
    return value


def public_error_code(value: object, *, fallback: str) -> str:
    """Accept an explicit public code, never arbitrary exception text."""

    if isinstance(value, str) and _PUBLIC_CODE.fullmatch(value):
        return value
    return fallback


def public_diagnostic_summary(error: str | None) -> str | None:
    """Return one bounded diagnostic line without private paths or tracebacks."""

    if not error:
        return None
    first_line = error.splitlines()[0].strip()
    if any(marker in first_line for marker in _INTERNAL_DIAGNOSTIC_MARKERS):
        return "The experiment runtime recorded an internal error."
    if _WINDOWS_PATH.search(first_line):
        return "The experiment runtime recorded an internal error."
    return first_line[:500]


def status_error_code(status_code: int) -> str:
    return _STATUS_CODES.get(status_code, "http_error")


def domain_error_code(error: Exception, *, fallback: str) -> str:
    candidate = str(error).partition(":")[0]
    if candidate.startswith(
        ("experiment_", "product_", "production_refresh_")
    ) and _PUBLIC_CODE.fullmatch(candidate):
        return candidate
    return fallback


def error_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    message_key: str | None = None,
    details: Mapping[str, object] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    resolved_code = public_error_code(code, fallback=status_error_code(status_code))
    resolved_message_key = message_key or resolved_code
    message = _PUBLIC_MESSAGES.get(
        resolved_message_key,
        _PUBLIC_MESSAGES.get(status_error_code(status_code), "The request could not be completed."),
    )
    correlation_id = request_id(request)
    response_headers = dict(headers or {})
    response_headers[REQUEST_ID_HEADER] = correlation_id
    return JSONResponse(
        status_code=status_code,
        content=ApiError(
            code=resolved_code,
            message=message,
            request_id=correlation_id,
            details=dict(details or {}),
        ).model_dump(),
        headers=response_headers,
    )
