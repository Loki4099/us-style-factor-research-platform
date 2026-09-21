"""The v0.25 application admits a single experiment write path."""

from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse


def is_retired_write(path: str, method: str) -> bool:
    if method in {"GET", "HEAD", "OPTIONS"}:
        return False
    return path.startswith("/api/v2/current/experiment-") or (
        path.startswith("/api/v2/current/products/") and path.endswith("/timing/run")
    )


def retire_legacy_writes(app: FastAPI, *, retire_experiments: bool = True) -> None:
    def retired(path: str, method: str) -> bool:
        if not retire_experiments and path.startswith("/api/v2/current/experiment-"):
            return False
        return is_retired_write(path, method)

    # Preserve archive/configuration decoding schemas, but never their write routes.
    historical_schemas = app.openapi().get("components", {}).get("schemas", {}).copy()
    app.router.routes[:] = [
        r
        for r in app.router.routes
        if not any(retired(getattr(r, "path", ""), m) for m in getattr(r, "methods", ()))
    ]

    app.openapi_schema = None
    app.openapi().setdefault("components", {}).setdefault("schemas", {}).update(historical_schemas)

    @app.middleware("http")
    async def reject_retired(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if retired(request.url.path, request.method):
            return JSONResponse(
                status_code=410,
                content={
                    "code": "legacy_write_retired",
                    "message": "Use the current framework experiment and product interfaces.",
                },
            )
        return await call_next(request)
