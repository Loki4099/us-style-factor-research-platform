from __future__ import annotations

import argparse
import json
import uuid
from dataclasses import asdict

from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v023.research_epoch_retirement import (
    ResearchEpochRetirementPreview,
    ResearchEpochRetirementResult,
    ResearchEpochRetirementService,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Preview or execute a fingerprint-bound current research epoch retirement"
    )
    parser.add_argument("--retain-round-id", action="append", default=[])
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--expected-preview-fingerprint")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    retained = tuple(uuid.UUID(value) for value in args.retain_round_id)
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    service = ResearchEpochRetirementService(engine)
    try:
        result: ResearchEpochRetirementPreview | ResearchEpochRetirementResult
        if not args.execute:
            result = service.preview(retained_round_ids=retained)
        else:
            if args.expected_preview_fingerprint is None:
                raise ValueError("--execute requires --expected-preview-fingerprint")
            result = service.execute(
                retained_round_ids=retained,
                expected_preview_fingerprint=args.expected_preview_fingerprint,
            )
        print(json.dumps(asdict(result), indent=2, default=str))
        return 0
    finally:
        engine.dispose()


def run() -> None:
    try:
        raise SystemExit(main())
    except ValueError as error:
        raise SystemExit(f"error: {error}") from error


if __name__ == "__main__":
    run()
