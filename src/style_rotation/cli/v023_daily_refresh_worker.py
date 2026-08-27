from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from sqlalchemy import Engine, text

from style_rotation.config.settings import get_settings
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v023.daily_refresh import due_target_sessions
from style_rotation.v023.daily_refresh_contracts import load_daily_refresh_policy
from style_rotation.v023.daily_refresh_runtime import Exact20DailyRefreshRuntime


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def _latest_completed(engine: Engine) -> date | None:
    with engine.connect() as connection:
        value = connection.scalar(
            text(
                "SELECT max(target_session) FROM ops.v023_data_refresh_run "
                "WHERE status='completed'"
            )
        )
    return value if isinstance(value, date) else None


def _due_session(engine: Engine, now: datetime) -> date | None:
    last = _latest_completed(engine)
    start = (last + timedelta(days=1)) if last else now.date() - timedelta(days=10)
    calendar = XNYSCalendarGenerator().generate(start, now.date())
    due = due_target_sessions(
        (item.session_date for item in calendar.sessions),
        last_completed_session=last,
        now=now,
        policy=load_daily_refresh_policy(),
    )
    # One catch-up generation contains the full overlap and may cover all
    # missing sessions, so the latest due target is the correct immutable head.
    return due[-1] if due else None


def _runtime(engine: Engine, worker_id: str) -> Exact20DailyRefreshRuntime:
    settings = get_settings()
    return Exact20DailyRefreshRuntime(
        engine,
        artifact_root=Path(settings.v022_payload_directory) / "v023_daily",
        manifest_path=Path("v0.23/manifests/us_etf_exact20_v1.json"),
        baseline_manifest_path=Path(
            "v0.23/artifacts/etf_exact20_canonical_wp2/canonical-manifest.v1.json"
        ),
        worker_key=worker_id,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="v0.23 exact20 daily refresh worker")
    parser.add_argument("--worker-id", default="v023-daily-refresh-worker-local")
    parser.add_argument("--target-session", type=_parse_date)
    parser.add_argument("--forever", action="store_true")
    parser.add_argument("--materialize-current", action="store_true")
    parser.add_argument("--poll-seconds", type=float, default=300.0)
    args = parser.parse_args()
    if args.poll_seconds <= 0:
        raise ValueError("poll seconds must be positive")
    engine = create_postgres_engine(get_settings().database_url)
    try:
        if args.materialize_current:
            consumer_result = _runtime(
                engine, args.worker_id
            ).materialize_current_consumers()
            print(json.dumps(asdict(consumer_result), default=str, ensure_ascii=False))
            return 0
        while True:
            target = args.target_session or _due_session(engine, datetime.now(UTC))
            if target is not None:
                result = _runtime(engine, args.worker_id).run_once(target_session=target)
                print(json.dumps(asdict(result), default=str, ensure_ascii=False))
            if not args.forever:
                return 0
            time.sleep(args.poll_seconds)
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
