"""Ephemeral ownership and idempotency around the v0.24 experiment scheduler.

Compiled plans and tasks deliberately live only in this process.  The API never
accepts a client-authored :class:`ExperimentPlan`; a later compile step registers
one here and returns only its opaque identifier to the browser session.
"""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from style_rotation.experiment.runtime import (
    ExperimentPlan,
    ExperimentRuntimeError,
    ExperimentTaskScheduler,
    ExperimentTaskSnapshot,
)


@dataclass(frozen=True, slots=True)
class CompiledExperimentPlan:
    compiled_experiment_id: uuid.UUID
    plan_fingerprint: str
    actor_key: str
    compiled_at: datetime


class ExperimentTaskControl:
    """Own browser-session experiment plans without permanent persistence."""

    def __init__(self, scheduler: ExperimentTaskScheduler) -> None:
        self._scheduler = scheduler
        self._lock = threading.RLock()
        self._plans: dict[uuid.UUID, tuple[str, ExperimentPlan, datetime]] = {}
        self._task_owners: dict[uuid.UUID, str] = {}
        self._submissions: dict[tuple[str, uuid.UUID], tuple[uuid.UUID, uuid.UUID]] = {}

    @property
    def execution_lane(self) -> ThreadPoolExecutor:
        return self._scheduler.execution_lane

    def register(self, plan: ExperimentPlan, *, actor_key: str) -> CompiledExperimentPlan:
        """Register one server-compiled plan and return an opaque session identity."""

        actor = _actor(actor_key)
        compiled_experiment_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"migratorybird:v0.24:compiled-experiment:{actor}:{plan.fingerprint}",
        )
        with self._lock:
            existing = self._plans.get(compiled_experiment_id)
            if existing is not None and (
                existing[0] != actor or existing[1].fingerprint != plan.fingerprint
            ):
                raise ExperimentRuntimeError("compiled_experiment_identity_conflict")
            compiled_at = existing[2] if existing is not None else datetime.now(UTC)
            self._plans[compiled_experiment_id] = (actor, plan, compiled_at)
        return CompiledExperimentPlan(
            compiled_experiment_id=compiled_experiment_id,
            plan_fingerprint=plan.fingerprint,
            actor_key=actor,
            compiled_at=compiled_at,
        )

    def submit(
        self,
        compiled_experiment_id: uuid.UUID,
        *,
        actor_key: str,
        idempotency_key: uuid.UUID,
    ) -> ExperimentTaskSnapshot:
        actor = _actor(actor_key)
        submission_key = (actor, idempotency_key)
        with self._lock:
            try:
                owner, plan, _compiled_at = self._plans[compiled_experiment_id]
            except KeyError as error:
                raise LookupError(
                    f"Compiled experiment not found: {compiled_experiment_id}"
                ) from error
            if owner != actor:
                raise LookupError(f"Compiled experiment not found: {compiled_experiment_id}")
            replay = self._submissions.get(submission_key)
            if replay is not None:
                replay_compiled_id, task_id = replay
                if replay_compiled_id != compiled_experiment_id:
                    raise ExperimentRuntimeError("experiment_submission_idempotency_key_was_reused")
                return self._owned_snapshot(task_id, actor)
            task_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                (
                    "migratorybird:v0.24:experiment-task:"
                    f"{actor}:{compiled_experiment_id}:{idempotency_key}"
                ),
            )
            snapshot = self._scheduler.submit(replace(plan, task_id=task_id))
            self._task_owners[task_id] = actor
            self._submissions[submission_key] = (compiled_experiment_id, task_id)
            return snapshot

    def get(self, task_id: uuid.UUID, *, actor_key: str) -> ExperimentTaskSnapshot:
        with self._lock:
            return self._owned_snapshot(task_id, _actor(actor_key))

    def cancel(self, task_id: uuid.UUID, *, actor_key: str) -> ExperimentTaskSnapshot:
        actor = _actor(actor_key)
        with self._lock:
            self._require_owner(task_id, actor)
            return self._scheduler.cancel(task_id)

    def retry(self, task_id: uuid.UUID, *, actor_key: str) -> ExperimentTaskSnapshot:
        actor = _actor(actor_key)
        with self._lock:
            self._require_owner(task_id, actor)
            return self._scheduler.retry(task_id)

    def release(self, task_id: uuid.UUID, *, actor_key: str) -> None:
        actor = _actor(actor_key)
        with self._lock:
            self._require_owner(task_id, actor)
            self._scheduler.release(task_id)
            self._task_owners.pop(task_id, None)
            stale_submissions = tuple(
                key for key, value in self._submissions.items() if value[1] == task_id
            )
            compiled_ids = {self._submissions[key][0] for key in stale_submissions}
            for key in stale_submissions:
                self._submissions.pop(key, None)
            active_compiled_ids = {value[0] for value in self._submissions.values()}
            for compiled_experiment_id in compiled_ids - active_compiled_ids:
                self._plans.pop(compiled_experiment_id, None)

    def close(self) -> None:
        self._scheduler.close()

    def _owned_snapshot(self, task_id: uuid.UUID, actor: str) -> ExperimentTaskSnapshot:
        self._require_owner(task_id, actor)
        return self._scheduler.get(task_id)

    def _require_owner(self, task_id: uuid.UUID, actor: str) -> None:
        if self._task_owners.get(task_id) != actor:
            # Do not reveal whether a task belongs to another local actor.
            raise LookupError(f"Experiment task not found: {task_id}")


def _actor(value: str) -> str:
    actor = value.strip()
    if not actor:
        raise ExperimentRuntimeError("experiment_actor_key_is_blank")
    return actor


__all__ = ["CompiledExperimentPlan", "ExperimentTaskControl"]
