from __future__ import annotations

import argparse

import uvicorn


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Start the MigratoryBird v0.24 research interface")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8000, type=int)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    uvicorn.run("style_rotation.api.app:create_app", factory=True, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
