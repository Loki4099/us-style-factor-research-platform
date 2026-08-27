from __future__ import annotations

import argparse
import json
import sys
import time
from contextlib import suppress
from pathlib import Path

from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v023.processing_diagnostic_jobs import (
    ProcessingDiagnosticJobService,
    ProcessingDiagnosticWorker,
)
from style_rotation.v023.processing_diagnostic_processor import (
    ProcessingDiagnosticProcessor,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Consume v0.23 processing-node diagnostic sidecars"
    )
    parser.add_argument("--worker-id", default="v023-processing-diagnostic-worker")
    parser.add_argument("--max-items", type=int, default=1)
    parser.add_argument("--forever", action="store_true")
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.max_items < 1 or args.poll_seconds <= 0:
        raise ValueError("diagnostic worker limits must be positive")
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    worker = ProcessingDiagnosticWorker(
        ProcessingDiagnosticJobService(engine),
        worker_key=args.worker_id,
        processor=ProcessingDiagnosticProcessor(
            engine,
            object_root=Path(settings.v022_payload_directory),
        ),
    )
    try:
        if args.forever:
            with suppress(KeyboardInterrupt):
                while True:
                    outcome = worker.run_once()
                    if outcome is None:
                        time.sleep(args.poll_seconds)
                    else:
                        print(json.dumps(outcome.to_document(), default=str), flush=True)
            return 0
        outcomes: list[dict[str, object]] = []
        for _ in range(args.max_items):
            outcome = worker.run_once()
            if outcome is None:
                break
            outcomes.append(outcome.to_document())
        print(json.dumps(outcomes, indent=2, default=str))
        return 0
    finally:
        engine.dispose()


def run() -> None:
    try:
        raise SystemExit(main())
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    run()
