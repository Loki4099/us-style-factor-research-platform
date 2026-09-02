from __future__ import annotations

import argparse
import json
import time
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from exchange_calendars.errors import NoSessionsError  # type: ignore[import-untyped]
from sqlalchemy import Engine, text

from style_rotation.config.settings import get_settings
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.refresh.contracts import load_daily_refresh_policy
from style_rotation.data.refresh.planning import due_target_sessions
from style_rotation.data.refresh.runtime import Exact20DailyRefreshRuntime
from style_rotation.data.refresh.stock_current import StockCurrentRefreshRuntime
from style_rotation.persistence.session import create_postgres_engine


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def _latest_completed(engine: Engine, dataset_key: str) -> date | None:
    with engine.connect() as connection:
        value = connection.scalar(
            text(
                "SELECT max(run.target_session) FROM ops.v023_data_refresh_run run "
                "JOIN data.v023_refresh_scope_snapshot scope ON "
                "scope.refresh_scope_snapshot_id=run.refresh_scope_snapshot_id "
                "WHERE run.status='completed' AND scope.dataset_key=:dataset"
            ),
            {"dataset": dataset_key},
        )
    return value if isinstance(value, date) else None


def _due_session(engine: Engine, now: datetime, dataset_key: str) -> date | None:
    last = _latest_completed(engine, dataset_key)
    start = (last + timedelta(days=1)) if last else now.date() - timedelta(days=10)
    try:
        calendar = XNYSCalendarGenerator().generate(start, now.date())
    except NoSessionsError:
        # A weekend or exchange holiday after the latest completed session is
        # an ordinary idle poll, not a worker-fatal calendar failure.
        return None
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


def _stock_runtime(engine: Engine, worker_id: str) -> StockCurrentRefreshRuntime:
    settings = get_settings()
    return StockCurrentRefreshRuntime(
        engine,
        artifact_root=Path(settings.v022_payload_directory) / "v023_daily",
        worker_key=f"{worker_id}:stock",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="v0.23 exact20 daily refresh worker")
    parser.add_argument("--worker-id", default="current-daily-refresh-worker-local")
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
            now = datetime.now(UTC)
            targets = (
                (
                    "etf",
                    args.target_session
                    or _due_session(engine, now, "us_etf_daily_market_exact20"),
                ),
                (
                    "stock",
                    args.target_session
                    or _due_session(
                        engine, now, "us_sp500_historical_daily_free_research_v1"
                    ),
                ),
            )
            for lane, target in targets:
                if target is None:
                    continue
                runtime = (
                    _runtime(engine, args.worker_id)
                    if lane == "etf"
                    else _stock_runtime(engine, args.worker_id)
                )
                try:
                    result = runtime.run_once(target_session=target)
                    print(json.dumps(asdict(result), default=str, ensure_ascii=False))
                except Exception as error:
                    print(
                        json.dumps(
                            {
                                "lane": lane,
                                "target_session": target,
                                "status": "failed",
                                "error_type": type(error).__name__,
                                "message": str(error),
                            },
                            default=str,
                            ensure_ascii=False,
                        )
                    )
                    if not args.forever:
                        raise
            if not args.forever:
                return 0
            time.sleep(args.poll_seconds)
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
