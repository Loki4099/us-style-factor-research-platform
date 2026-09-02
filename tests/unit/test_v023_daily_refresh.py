from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import MagicMock

import pytest

import style_rotation.cli.daily_refresh_worker as daily_refresh_worker
from style_rotation.data.refresh.contracts import load_daily_refresh_policy
from style_rotation.data.refresh.planning import (
    RefreshScopeSnapshot,
    RefreshStage,
    RefreshStateMachine,
    RefreshSubject,
    due_target_sessions,
    plan_incremental_refresh,
)

_HASH = "1" * 64


def test_scheduler_treats_weekend_after_latest_session_as_idle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        daily_refresh_worker,
        "_latest_completed",
        lambda _engine, _dataset_key: date(2026, 8, 28),
    )

    assert daily_refresh_worker._due_session(
        MagicMock(),
        datetime(2026, 8, 29, 12, tzinfo=UTC),
        "us_etf_daily_market_exact20",
    ) is None


def _scope() -> RefreshScopeSnapshot:
    policy = load_daily_refresh_policy()
    return RefreshScopeSnapshot(
        dataset_key="us_etf_daily_market_exact20",
        asset_domain="etf",
        subjects=(
            RefreshSubject(
                subject_key="security.spy",
                subject_type="security",
                provider_key="yahoo_chart",
                provider_symbol="SPY",
                cold_start=date(2004, 12, 31),
                required_history_sessions=504,
            ),
        ),
        availability_policy_fingerprint=policy.fingerprint,
        provider_contract_fingerprint=_HASH,
        cleaning_version_fingerprint="2" * 64,
        calendar_version_fingerprint="3" * 64,
    )


def test_scheduler_uses_explicit_sessions_and_safe_close_delay() -> None:
    policy = load_daily_refresh_policy()
    sessions = (date(2026, 8, 21), date(2026, 8, 24), date(2026, 8, 25))

    due = due_target_sessions(
        sessions,
        last_completed_session=date(2026, 8, 21),
        now=datetime(2026, 8, 25, 0, 0, tzinfo=UTC),
        policy=policy,
    )

    assert due == (date(2026, 8, 24),)


def test_incremental_plan_is_stable_and_keeps_overlap() -> None:
    policy = load_daily_refresh_policy()
    first = plan_incremental_refresh(
        _scope(),
        target_session=date(2026, 8, 25),
        watermarks={"security.spy": date(2026, 8, 24)},
        policy=policy,
    )
    second = plan_incremental_refresh(
        _scope(),
        target_session=date(2026, 8, 25),
        watermarks={"security.spy": date(2026, 8, 24)},
        policy=policy,
    )

    assert first.generation.fingerprint == second.generation.fingerprint
    assert first.acquisition_slices[0].start < date(2026, 8, 24)
    assert first.acquisition_slices[0].end_exclusive == date(2026, 8, 26)


def test_late_revision_requires_successor_parent() -> None:
    policy = load_daily_refresh_policy()

    with pytest.raises(ValueError, match="successor generations require a parent"):
        plan_incremental_refresh(
            _scope(),
            target_session=date(2026, 8, 25),
            watermarks={},
            policy=policy,
            generation_ordinal=2,
            refresh_mode="late_revision",
        )


def test_refresh_state_machine_rejects_skips_and_terminal_mutation() -> None:
    assert RefreshStateMachine.transition(
        RefreshStage.PLANNED, RefreshStage.ACQUIRING
    ) == RefreshStage.ACQUIRING
    with pytest.raises(ValueError, match="invalid refresh transition"):
        RefreshStateMachine.transition(RefreshStage.PLANNED, RefreshStage.QUALITY)
    with pytest.raises(ValueError, match="invalid refresh transition"):
        RefreshStateMachine.transition(RefreshStage.COMPLETED, RefreshStage.ACQUIRING)
