from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import NoReturn

from style_rotation import __version__
from style_rotation.config.settings import get_settings
from style_rotation.persistence.database import database_status


def _db_status(as_json: bool) -> int:
    status = database_status(get_settings().database_url)
    if as_json:
        print(json.dumps(status.to_dict(), indent=2))
    else:
        revision = status.current_revision or "unversioned"
        print(f"database={status.database_name} revision={revision}")
        print(f"schemas={','.join(status.present_schemas) or '-'}")
        print(f"missing={','.join(status.missing_schemas) or '-'}")
    return 0


def _run_api(host: str, port: int) -> int:
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("The unauthenticated v0.24 API may only bind to a loopback address")

    import uvicorn

    uvicorn.run(
        "style_rotation.api.app:create_app",
        factory=True,
        host=host,
        port=port,
        reload=False,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="style-rotation",
        description="MigratoryBird v0.24 research platform",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    db_parser = subparsers.add_parser("db", help="Inspect database status")
    db_subparsers = db_parser.add_subparsers(dest="db_command", required=True)
    db_status_parser = db_subparsers.add_parser(
        "status", help="Show migration and schema status"
    )
    db_status_parser.add_argument("--json", action="store_true", dest="as_json")
    db_status_parser.set_defaults(handler=lambda args: _db_status(args.as_json))

    api_parser = subparsers.add_parser("api", help="Run the local API")
    api_parser.add_argument("--host", default="127.0.0.1")
    api_parser.add_argument("--port", type=int, default=8000)
    api_parser.set_defaults(handler=lambda args: _run_api(args.host, args.port))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    requested = tuple(argv) if argv is not None else tuple(sys.argv[1:])
    _require_v024_cli_lane(requested)
    args = build_parser().parse_args(requested)
    handler = args.handler
    result: int = handler(args)
    return result


def _require_v024_cli_lane(argv: tuple[str, ...]) -> None:
    """Expose only commands whose v0.24 behavior is currently authoritative."""

    if not argv or argv[0] in {"-h", "--help", "--version", "api"}:
        return
    if argv[0] == "db" and (len(argv) == 1 or argv[1] in {"-h", "--help", "status"}):
        return
    raise ValueError(
        "v0.24_legacy_cli_quarantined: this command still publishes a retired "
        "database or artifact identity and has no verified v0.24 replacement"
    )


def run() -> NoReturn:
    try:
        exit_code = main()
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        exit_code = 2
    raise SystemExit(exit_code)


if __name__ == "__main__":
    run()
