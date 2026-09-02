from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from threading import Event, Thread

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from style_rotation.config.settings import get_settings
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.runtime.database_failure import classify_database_failure
from style_rotation.runtime.product_decision_worker import (
    ProductDecisionWorker,
    ProductDecisionWorkerOutcome,
)
from style_rotation.runtime.product_input_refresh import ProductInputRefreshService
from style_rotation.runtime.product_recommendation_worker import (
    ProductRecommendationWorker,
    ProductRecommendationWorkerOutcome,
)
from style_rotation.runtime.source_identity import current_python_source_fingerprint
from style_rotation.runtime.suite_worker_readiness import (
    PRODUCT_RUNTIME_CONTRACT_VERSION,
    LocalSuiteWorkerHeartbeat,
    default_product_heartbeat_path,
)

_HEARTBEAT_REFRESH_SECONDS = 2.0


def _with_heartbeat[T](
    operation: Callable[[], T],
    heartbeat: LocalSuiteWorkerHeartbeat,
    *,
    worker_key: str,
) -> T:
    stop = Event()
    errors: list[Exception] = []

    def refresh() -> None:
        while not stop.wait(_HEARTBEAT_REFRESH_SECONDS):
            try:
                heartbeat.write(worker_key=worker_key, state="working")
            except Exception as error:  # pragma: no cover - platform I/O failure
                errors.append(error)
                return

    heartbeat.write(worker_key=worker_key, state="working")
    thread = Thread(target=refresh, name=f"{worker_key}-heartbeat", daemon=True)
    thread.start()
    try:
        result = operation()
    finally:
        stop.set()
        thread.join()
    if errors:
        raise RuntimeError("Current Product worker heartbeat refresh failed") from errors[0]
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Execute due prospective v0.22 Product Decision sessions"
    )
    parser.add_argument("--worker-id", default="v022-product-worker")
    parser.add_argument("--max-items", type=int, default=1)
    parser.add_argument("--forever", action="store_true")
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument("--input-refresh-limit", type=int, default=50)
    parser.add_argument("--input-actor-key")
    parser.add_argument("--database-retry-max-seconds", type=float, default=30.0)
    return parser


def _next_database_retry_delay(current: float, maximum: float) -> float:
    if current <= 0 or maximum <= 0:
        raise ValueError("database retry delays must be positive")
    return min(maximum, current * 2)


def _is_retryable_database_error(error: DBAPIError) -> bool:
    """Retry only connectivity/capacity failures, never SQL or contract defects."""

    failure = classify_database_failure(error)
    return bool(failure is not None and failure.retryable and not failure.halt_worker)


def _run_cycle(
    worker: ProductDecisionWorker,
    inputs: ProductInputRefreshService,
    *,
    observed_at: datetime,
    actor_key: str,
    refresh_limit: int,
) -> tuple[int, ProductDecisionWorkerOutcome]:
    prepared = inputs.prepare_pending(
        observed_at=observed_at,
        actor_key=actor_key,
        limit=refresh_limit,
    )
    return len(prepared), worker.run_once(observed_at=observed_at)


def _run_recommendation_cycle(
    worker: ProductRecommendationWorker, *, observed_at: datetime
) -> tuple[int, ProductRecommendationWorkerOutcome]:
    queued = worker.enqueue_due(observed_at=observed_at)
    return queued, worker.run_once(observed_at=observed_at)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.max_items < 1:
        raise ValueError("max-items must be positive")
    if args.poll_seconds <= 0:
        raise ValueError("poll-seconds must be positive")
    if args.input_refresh_limit < 1 or args.input_refresh_limit > 500:
        raise ValueError("input-refresh-limit must be between 1 and 500")
    if args.database_retry_max_seconds <= 0:
        raise ValueError("database-retry-max-seconds must be positive")
    settings = get_settings()
    engine = create_postgres_engine(settings.database_url)
    worker = ProductDecisionWorker(
        engine,
        payload_directory=settings.v022_payload_directory,
        worker_key=args.worker_id,
    )
    inputs = ProductInputRefreshService(engine)
    recommendations = ProductRecommendationWorker(
        engine,
        payload_directory=settings.v022_payload_directory,
        worker_key=f"{args.worker_id}:recommendation",
    )
    input_actor_key = args.input_actor_key or f"{args.worker_id}:input-refresh"
    with engine.connect() as identity_connection:
        alembic_head = str(
            identity_connection.scalar(text("SELECT version_num FROM alembic_version"))
        )
    heartbeat = LocalSuiteWorkerHeartbeat(
        default_product_heartbeat_path(),
        expected_source_fingerprint=current_python_source_fingerprint(),
        expected_alembic_head=alembic_head,
        expected_runtime_contract_version=PRODUCT_RUNTIME_CONTRACT_VERSION,
    )
    outcomes: list[dict[str, object]] = []
    stopped_cleanly = False
    try:
        heartbeat.write(worker_key=args.worker_id, state="ready")
        if args.forever:
            database_retry_delay = min(args.poll_seconds, args.database_retry_max_seconds)
            with suppress(KeyboardInterrupt):
                while True:
                    try:
                        prepared_count, outcome, queued_count, recommendation_outcome = (
                            _with_heartbeat(
                                lambda: (
                                    *_run_cycle(
                                        worker,
                                        inputs,
                                        observed_at=datetime.now(UTC),
                                        actor_key=input_actor_key,
                                        refresh_limit=args.input_refresh_limit,
                                    ),
                                    *_run_recommendation_cycle(
                                        recommendations,
                                        observed_at=datetime.now(UTC),
                                    ),
                                ),
                                heartbeat,
                                worker_key=args.worker_id,
                            )
                        )
                    except DBAPIError as error:
                        if not _is_retryable_database_error(error):
                            raise
                        engine.dispose()
                        summary = f"{type(error).__name__}: {error}"
                        heartbeat.write(
                            worker_key=args.worker_id,
                            state="error",
                            error_summary=(
                                "database_temporarily_unavailable; retrying in "
                                f"{database_retry_delay:.1f}s; {summary}"
                            ),
                        )
                        print(
                            json.dumps(
                                {
                                    "status": "database_temporarily_unavailable",
                                    "retry_seconds": database_retry_delay,
                                    "error": summary,
                                }
                            ),
                            flush=True,
                        )
                        time.sleep(database_retry_delay)
                        database_retry_delay = _next_database_retry_delay(
                            database_retry_delay, args.database_retry_max_seconds
                        )
                        continue
                    database_retry_delay = min(
                        args.poll_seconds, args.database_retry_max_seconds
                    )
                    heartbeat.write(worker_key=args.worker_id, state="ready")
                    if prepared_count:
                        print(
                            json.dumps(
                                {"status": "inputs_prepared", "count": prepared_count}
                            ),
                            flush=True,
                        )
                    if queued_count or recommendation_outcome.status != "idle":
                        print(
                            json.dumps(
                                {
                                    "status": "recommendation_cycle",
                                    "queued": queued_count,
                                    "outcome": asdict(recommendation_outcome),
                                },
                                default=str,
                            ),
                            flush=True,
                        )
                    if outcome.status in {"idle", "waiting_for_input"}:
                        if outcome.status == "waiting_for_input":
                            print(json.dumps(asdict(outcome), default=str), flush=True)
                        time.sleep(args.poll_seconds)
                        continue
                    print(json.dumps(asdict(outcome), default=str), flush=True)
            stopped_cleanly = True
            return 0
        for _ in range(args.max_items):
            _prepared_count, outcome, _queued_count, recommendation_outcome = (
                _with_heartbeat(
                    lambda: (
                        *_run_cycle(
                            worker,
                            inputs,
                            observed_at=datetime.now(UTC),
                            actor_key=input_actor_key,
                            refresh_limit=args.input_refresh_limit,
                        ),
                        *_run_recommendation_cycle(
                            recommendations,
                            observed_at=datetime.now(UTC),
                        ),
                    ),
                    heartbeat,
                    worker_key=args.worker_id,
                )
            )
            heartbeat.write(worker_key=args.worker_id, state="ready")
            outcomes.append(asdict(outcome))
            if recommendation_outcome.status != "idle":
                outcomes.append(
                    {
                        "status": "recommendation_cycle",
                        **asdict(recommendation_outcome),
                    }
                )
            if outcome.status == "idle" and recommendation_outcome.status == "idle":
                break
        stopped_cleanly = True
    except Exception as error:
        heartbeat.write(
            worker_key=args.worker_id,
            state="error",
            error_summary=f"{type(error).__name__}: {error}",
        )
        raise
    finally:
        if stopped_cleanly:
            heartbeat.write(worker_key=args.worker_id, state="stopped")
        engine.dispose()
    print(json.dumps(outcomes, indent=2, default=str))
    return 0


def run() -> None:
    try:
        raise SystemExit(main())
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        raise SystemExit(2) from error


if __name__ == "__main__":
    run()
