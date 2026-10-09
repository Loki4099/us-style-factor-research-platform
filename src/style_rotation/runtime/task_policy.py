"""Task identity and stage guards; computation stays separate from maintenance."""

import hashlib
import time
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

TASK_TIMINGS = ContextVar("pipeline_task_timings", default=None)

CURRENT_GUARD = ContextVar("pipeline_input_guard", default=None)


def require_current():
    guard = CURRENT_GUARD.get()
    if guard is not None and not guard():
        raise ValueError("task_inputs_superseded")


def failure_state(kind, error):
    message = str(error).lower()
    if any(code in message for code in ("superseded", "inputs_changed", "active_version_differs")):
        return "superseded"
    if "task_publication_verification_failed" in message:
        return "blocked"
    if kind not in {"recommend", "backtest"}:
        return "retry"
    if isinstance(error, (OSError, TimeoutError, ConnectionError)) or any(
        code in message
        for code in (
            "waiting_for",
            "not_ready",
            "unavailable",
            "already_active",
            "interrupted",
            "worker_stopped",
            "heartbeat",
            "publication_verification",
            "head_changed",
        )
    ):
        return "retry"
    if isinstance(error, (ValueError, LookupError)):
        return "blocked"
    return "retry"


@lru_cache(maxsize=1)
def computation_code_identity():
    root = Path(__file__).resolve().parents[1]
    digest = hashlib.sha256(b"pipeline_compute_v5")
    # Changes to computation/identity/maintenance adapters release deterministic blockers.
    for area in (
        "experiment",
        "factor",
        "model",
        "signal",
        "strategy",
        "product",
        "runtime",
        "data",
        "catalog",
    ):
        for path in sorted((root / area).rglob("*.py")):
            digest.update(path.relative_to(root).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def submit_measured(lane, operation, *args, check_guard=True, **kwargs):
    """Capture the caller's task timing, without leaking context between executor jobs."""
    timing = TASK_TIMINGS.get()
    guard = CURRENT_GUARD.get() if check_guard else None
    queued = time.perf_counter()

    def invoke():
        if timing is not None:
            timing["compute_lane_queue_seconds"] += time.perf_counter() - queued
        if guard is not None and not guard():
            raise ValueError("task_inputs_superseded")
        return operation(*args, **kwargs)

    return lane.submit(invoke)


def maintenance_policy(kind, subject):
    """Explicit migration identity; restarts alone never reset provider backoff."""
    if kind == "research" and subject == "us_stock_sp500":
        return "reviewed_corporate_action_continuation_v2"
    if kind == "research" and subject in {
        "us_etf_exact20",
        "cn_etf_style9_plus_star1",
        "cn_etf_industry6",
    }:
        return "dated_fixed_etf_membership_v1"
    if subject in {"us_stock_sp500", "us_etf_exact20"} and kind in {"research", "refresh"}:
        return "canonical_rate_publication_v1"
    if kind == "research":
        return "canonical_reference_completion_v3"
    return {
        ("refresh", "vix"): "vix_mature_publication_v2",
    }.get((kind, subject))
