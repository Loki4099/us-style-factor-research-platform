from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection, RowMapping

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.runtime.dag import finalize_released_graph_run
from style_rotation.runtime.retention_lock import v022_retention_guard


@dataclass(frozen=True, slots=True)
class ResearchEpochRound:
    research_round_id: uuid.UUID
    graph_draft_id: uuid.UUID
    draft_key: str
    draft_status: str
    nonterminal_work_count: int


@dataclass(frozen=True, slots=True)
class ResearchEpochRetirementPreview:
    preview_fingerprint: str
    active_round_count: int
    retained_round_ids: tuple[uuid.UUID, ...]
    retirement_rounds: tuple[ResearchEpochRound, ...]


@dataclass(frozen=True, slots=True)
class ResearchEpochRetirementResult:
    preview_fingerprint: str
    retired_round_count: int
    retained_round_count: int
    released_graph_run_count: int


class ResearchEpochRetirementService:
    """Cut an obsolete research epoch from live retention without deleting evidence."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def preview(
        self,
        *,
        retained_round_ids: tuple[uuid.UUID, ...],
    ) -> ResearchEpochRetirementPreview:
        retained = _normalized_round_ids(retained_round_ids)
        with self._engine.connect() as connection:
            rows = _active_round_rows(connection, lock=False)
        return _build_preview(rows, retained)

    def execute(
        self,
        *,
        retained_round_ids: tuple[uuid.UUID, ...],
        expected_preview_fingerprint: str,
    ) -> ResearchEpochRetirementResult:
        if len(expected_preview_fingerprint) != 64:
            raise ValueError("epoch_retirement_preview_fingerprint_invalid")
        retained = _normalized_round_ids(retained_round_ids)
        with v022_retention_guard(self._engine), self._engine.begin() as connection:
            preview = _build_preview(_active_round_rows(connection, lock=True), retained)
            if preview.preview_fingerprint != expected_preview_fingerprint:
                raise ValueError("epoch_retirement_preview_changed")
            released_run_ids: set[uuid.UUID] = set()
            for item in preview.retirement_rounds:
                run_ids = _round_graph_run_ids(connection, item.research_round_id)
                for graph_run_id in run_ids:
                    connection.execute(
                        text("SELECT workspace.v022_release_graph_run(:run)"),
                        {"run": graph_run_id},
                    )
                    finalize_released_graph_run(connection, graph_run_id)
                    released_run_ids.add(graph_run_id)
                reset_key = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    (
                        "bird:v0.23:research-epoch-retirement:"
                        f"{preview.preview_fingerprint}:{item.research_round_id}"
                    ),
                )
                updated = connection.execute(
                    text(
                        "UPDATE workspace.v022_research_round "
                        "SET status='gc_pending',closed_at=now(),"
                        "close_reason='epoch_retired',reset_idempotency_key=:reset "
                        "WHERE research_round_id=:round AND status='active'"
                    ),
                    {"round": item.research_round_id, "reset": reset_key},
                )
                if updated.rowcount != 1:
                    raise ValueError("epoch_retirement_round_changed")
                connection.execute(
                    text(
                        "UPDATE workspace.v022_graph_draft "
                        "SET status='archived',updated_at=now() "
                        "WHERE graph_draft_id=:draft"
                    ),
                    {"draft": item.graph_draft_id},
                )
        return ResearchEpochRetirementResult(
            preview_fingerprint=preview.preview_fingerprint,
            retired_round_count=len(preview.retirement_rounds),
            retained_round_count=len(preview.retained_round_ids),
            released_graph_run_count=len(released_run_ids),
        )


def _normalized_round_ids(round_ids: tuple[uuid.UUID, ...]) -> tuple[uuid.UUID, ...]:
    normalized = tuple(sorted(set(round_ids), key=str))
    if len(normalized) != len(round_ids):
        raise ValueError("epoch_retirement_retained_round_duplicate")
    return normalized


def _active_round_rows(connection: Connection, *, lock: bool) -> tuple[RowMapping, ...]:
    if lock:
        connection.execute(
            text(
                "SELECT research_round_id FROM workspace.v022_research_round "
                "WHERE status='active' ORDER BY research_round_id FOR UPDATE"
            )
        ).all()
    return tuple(
        connection.execute(
            text(
                """
                SELECT round.research_round_id,round.root_graph_draft_id,
                       draft.draft_key,draft.status AS draft_status,
                       count(DISTINCT work.graph_work_item_id) FILTER (
                         WHERE work.status NOT IN (
                           'completed','reused','failed','cancelled',
                           'blocked_upstream_failed','blocked_upstream_cancelled'
                         )
                       ) AS nonterminal_work_count
                  FROM workspace.v022_research_round round
                  JOIN workspace.v022_graph_draft draft
                    ON draft.graph_draft_id=round.root_graph_draft_id
                  LEFT JOIN experiment.v022_suite_launch_batch_round batch_round
                    ON batch_round.research_round_id=round.research_round_id
                  LEFT JOIN experiment.v022_suite_launch_batch_child child
                    ON child.suite_launch_batch_id=batch_round.suite_launch_batch_id
                  LEFT JOIN experiment.v022_research_suite_graph_run_binding suite_run
                    ON suite_run.research_suite_id=child.research_suite_id
                  LEFT JOIN workspace.v022_graph_work_consumer consumer
                    ON consumer.graph_run_id=suite_run.graph_run_id
                  LEFT JOIN workspace.v022_graph_work_item work
                    ON work.graph_work_item_id=consumer.graph_work_item_id
                 WHERE round.status='active'
                 GROUP BY round.research_round_id,round.root_graph_draft_id,
                          draft.draft_key,draft.status
                 ORDER BY round.research_round_id
                """
            )
        ).mappings()
    )


def _build_preview(
    rows: tuple[RowMapping, ...],
    retained_round_ids: tuple[uuid.UUID, ...],
) -> ResearchEpochRetirementPreview:
    active_ids = {uuid.UUID(str(row["research_round_id"])) for row in rows}
    missing = set(retained_round_ids) - active_ids
    if missing:
        raise ValueError("epoch_retirement_retained_round_not_active")
    retirement_rounds = tuple(
        ResearchEpochRound(
            research_round_id=uuid.UUID(str(row["research_round_id"])),
            graph_draft_id=uuid.UUID(str(row["root_graph_draft_id"])),
            draft_key=str(row["draft_key"]),
            draft_status=str(row["draft_status"]),
            nonterminal_work_count=int(row["nonterminal_work_count"] or 0),
        )
        for row in rows
        if uuid.UUID(str(row["research_round_id"])) not in retained_round_ids
    )
    semantic = {
        "contract_version": "v0.23.research_epoch_retirement.v1",
        "active_round_ids": sorted(str(value) for value in active_ids),
        "retained_round_ids": [str(value) for value in retained_round_ids],
        "retirement_rounds": [
            {
                "research_round_id": str(item.research_round_id),
                "graph_draft_id": str(item.graph_draft_id),
                "draft_key": item.draft_key,
                "draft_status": item.draft_status,
                "nonterminal_work_count": item.nonterminal_work_count,
            }
            for item in retirement_rounds
        ],
    }
    return ResearchEpochRetirementPreview(
        preview_fingerprint=sha256_hexdigest(semantic),
        active_round_count=len(rows),
        retained_round_ids=retained_round_ids,
        retirement_rounds=retirement_rounds,
    )


def _round_graph_run_ids(
    connection: Connection,
    research_round_id: uuid.UUID,
) -> tuple[uuid.UUID, ...]:
    return tuple(
        uuid.UUID(str(row[0]))
        for row in connection.execute(
            text(
                """
                SELECT DISTINCT binding.graph_run_id
                  FROM experiment.v022_suite_launch_batch_round batch_round
                  JOIN experiment.v022_suite_launch_batch_child child
                    ON child.suite_launch_batch_id=batch_round.suite_launch_batch_id
                  JOIN experiment.v022_research_suite_graph_run_binding binding
                    ON binding.research_suite_id=child.research_suite_id
                 WHERE batch_round.research_round_id=:round
                """
            ),
            {"round": research_round_id},
        )
    )
