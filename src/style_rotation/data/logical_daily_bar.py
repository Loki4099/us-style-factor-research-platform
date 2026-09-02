from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from uuid import UUID

import pandas as pd
from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection, RowMapping
from sqlalchemy.sql.elements import TextClause

_STREAM_FIELDS = frozenset(
    {
        "open_raw",
        "open_adj",
        "high_raw",
        "low_raw",
        "close_raw",
        "close_adj",
        "adjustment_factor",
        "volume_raw",
    }
)
_HISTORY_TIMEOUT_MS = 30_000
_MARKET_TIMEOUT_MS = 120_000
_MAX_MATERIALIZED_MARKET_ROWS = 10_000_000


def _set_statement_timeout(connection: Connection, timeout_ms: int) -> None:
    connection.execute(
        text("SELECT set_config('statement_timeout',:timeout,true)"),
        {"timeout": f"{timeout_ms}ms"},
    )

_HISTORY_START = text(
    """
    WITH requested_asset AS (
      SELECT unnest(CAST(:asset_ids AS uuid[])) AS asset_id
    ), bounded_session AS (
      SELECT direct_hit.session_date
        FROM requested_asset requested
        CROSS JOIN LATERAL (
          SELECT direct.session_date
            FROM data.daily_bar direct
           WHERE direct.dataset_publication_id=:dataset
             AND direct.asset_id=requested.asset_id
             AND direct.session_date<=:evaluation_start
           ORDER BY direct.session_date DESC
           LIMIT :session_count
        ) direct_hit
      UNION
      SELECT base_hit.session_date
        FROM data.v023_dataset_overlay_binding binding
        CROSS JOIN requested_asset requested
        CROSS JOIN LATERAL (
          SELECT base.session_date
            FROM data.daily_bar base
           WHERE base.dataset_publication_id=binding.base_dataset_publication_id
             AND base.asset_id=requested.asset_id
             AND base.session_date<=:evaluation_start
           ORDER BY base.session_date DESC
           LIMIT :session_count
        ) base_hit
       WHERE binding.overlay_dataset_publication_id=:dataset
    )
    SELECT min(session_date)
      FROM (
        SELECT session_date
          FROM bounded_session
         ORDER BY session_date DESC
         LIMIT :session_count
      ) history
    """
)


def _bounded_logical_bar_sql(source_fields: frozenset[str]) -> str:
    """Return one date-pruned sparse-overlay resolver.

    Rows before ``overlay_start`` can only come from the base Dataset.  Rows on
    and after that boundary are resolved with an overlay-first DISTINCT ON.
    This preserves sparse-overlay fallback without the cardinality-sensitive
    anti join which previously compared the full history with every overlay
    replacement row.
    """

    if not source_fields or not source_fields.issubset(_STREAM_FIELDS):
        raise ValueError("Logical daily-bar fields are invalid")
    direct_fields = ",".join(f"direct.{field}" for field in sorted(source_fields))
    base_fields = ",".join(f"base.{field}" for field in sorted(source_fields))
    candidate_fields = ",".join(f"candidate.{field}" for field in sorted(source_fields))
    return f"""
      WITH binding AS MATERIALIZED (
        SELECT base_dataset_publication_id,overlay_start
          FROM data.v023_dataset_overlay_binding
         WHERE overlay_dataset_publication_id=:dataset
      ), post_candidate AS (
        SELECT base.asset_id,base.session_date,{base_fields},
               base.dataset_publication_id AS source_dataset_publication_id,0 AS priority
          FROM binding
          JOIN data.daily_bar base
            ON base.dataset_publication_id=binding.base_dataset_publication_id
           AND base.asset_id=ANY(CAST(:asset_ids AS uuid[]))
           AND base.session_date BETWEEN GREATEST(:coverage_start,binding.overlay_start)
                                     AND :coverage_end
        UNION ALL
        SELECT direct.asset_id,direct.session_date,{direct_fields},
               direct.dataset_publication_id AS source_dataset_publication_id,1 AS priority
          FROM binding
          JOIN data.daily_bar direct
            ON direct.dataset_publication_id=:dataset
           AND direct.asset_id=ANY(CAST(:asset_ids AS uuid[]))
           AND direct.session_date BETWEEN GREATEST(:coverage_start,binding.overlay_start)
                                       AND :coverage_end
      )
      SELECT direct.asset_id,direct.session_date,{direct_fields},
             direct.dataset_publication_id AS source_dataset_publication_id
        FROM data.daily_bar direct
       WHERE direct.dataset_publication_id=:dataset
         AND direct.asset_id=ANY(CAST(:asset_ids AS uuid[]))
         AND direct.session_date BETWEEN :coverage_start AND :coverage_end
         AND NOT EXISTS (SELECT 1 FROM binding)
      UNION ALL
      SELECT base.asset_id,base.session_date,{base_fields},
             base.dataset_publication_id AS source_dataset_publication_id
        FROM binding
        JOIN data.daily_bar base
          ON base.dataset_publication_id=binding.base_dataset_publication_id
         AND base.asset_id=ANY(CAST(:asset_ids AS uuid[]))
         AND base.session_date BETWEEN :coverage_start AND :coverage_end
         AND base.session_date<binding.overlay_start
      UNION ALL
      (
      SELECT DISTINCT ON (candidate.asset_id,candidate.session_date)
             candidate.asset_id,candidate.session_date,{candidate_fields},
             candidate.source_dataset_publication_id
       FROM post_candidate candidate
       ORDER BY candidate.asset_id,candidate.session_date,candidate.priority DESC
      )
    """


_MARKET_FIELDS = frozenset(_STREAM_FIELDS - {"open_adj"})
_MARKET_INPUT = text(
    f"""
    WITH logical_bar AS ({_bounded_logical_bar_sql(_MARKET_FIELDS)})
    SELECT bar.asset_id,bar.session_date,bar.open_raw,bar.high_raw,bar.low_raw,
           bar.close_raw,bar.close_adj,bar.adjustment_factor,bar.volume_raw,
           COALESCE(action.split_ratio,0) AS split_ratio
      FROM logical_bar bar
      LEFT JOIN data.corporate_action action
        ON action.dataset_publication_id=bar.source_dataset_publication_id
       AND action.asset_id=bar.asset_id
       AND action.effective_date=bar.session_date
     ORDER BY bar.asset_id,bar.session_date
    """
)

_ADJUSTED_OPEN_INPUT = text(
    f"""
    WITH logical_bar AS ({_bounded_logical_bar_sql(frozenset({'open_adj'}))})
    SELECT asset_id,session_date,open_adj
      FROM logical_bar
     ORDER BY asset_id,session_date
    """
)


def _validate_market_materialization_bound(
    asset_ids: tuple[UUID, ...], coverage_start: str, coverage_end: str
) -> None:
    try:
        start = date.fromisoformat(coverage_start)
        end = date.fromisoformat(coverage_end)
    except ValueError as error:
        raise ValueError("Market coverage dates must use ISO format") from error
    if start > end:
        raise ValueError("Market coverage start must not exceed coverage end")
    # Calendar days are a conservative pre-query upper bound on governed
    # exchange sessions. The post-query row budget remains a second fence.
    maximum_rows = len(asset_ids) * ((end - start).days + 1)
    if maximum_rows > _MAX_MATERIALIZED_MARKET_ROWS:
        raise RuntimeError("Logical daily-bar request exceeds its pre-query row budget")


class LogicalDailyBarReader:
    """Read one bounded overlay-aware daily-bar surface for Suite and Product."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def history_start(
        self,
        *,
        dataset_publication_id: UUID,
        asset_ids: tuple[UUID, ...],
        evaluation_start: date,
        required_history: int,
    ) -> date:
        if not asset_ids or required_history < 0:
            raise ValueError("Logical daily-bar history identity is invalid")
        with self._engine.connect() as connection:
            _set_statement_timeout(connection, _HISTORY_TIMEOUT_MS)
            value = connection.scalar(
                _HISTORY_START,
                {
                    "dataset": dataset_publication_id,
                    "asset_ids": list(asset_ids),
                    "evaluation_start": evaluation_start,
                    "session_count": required_history + 1,
                },
            )
        if not isinstance(value, date):
            raise ValueError("Dataset has no sessions at or before evaluation_start")
        return value

    def market_input_frame(
        self,
        *,
        dataset_publication_id: UUID,
        asset_ids: tuple[UUID, ...],
        coverage_start: str,
        coverage_end: str,
    ) -> pd.DataFrame:
        if not asset_ids:
            raise ValueError("asset_ids must not be empty")
        _validate_market_materialization_bound(asset_ids, coverage_start, coverage_end)
        with self._engine.connect() as connection:
            _set_statement_timeout(connection, _MARKET_TIMEOUT_MS)
            frame = pd.read_sql_query(
                _MARKET_INPUT,
                connection,
                params={
                    "dataset": dataset_publication_id,
                    "asset_ids": list(asset_ids),
                    "coverage_start": coverage_start,
                    "coverage_end": coverage_end,
                },
            )
        if len(frame) > _MAX_MATERIALIZED_MARKET_ROWS:
            raise RuntimeError("Logical daily-bar materialization exceeded its row budget")
        return frame

    def iter_market_rows(
        self,
        *,
        dataset_publication_id: UUID,
        asset_ids: tuple[UUID, ...],
        coverage_start: date,
        coverage_end: date,
        source_fields: frozenset[str],
        batch_rows: int = 50_000,
    ) -> Iterator[RowMapping]:
        if (
            not asset_ids
            or coverage_start > coverage_end
            or batch_rows < 1
            or not source_fields
            or not source_fields.issubset(_STREAM_FIELDS)
        ):
            raise ValueError("Logical daily-bar stream identity is invalid")
        selected_fields = ",".join(sorted(source_fields))
        statement = text(
            f"""
            WITH logical_bar AS ({_bounded_logical_bar_sql(source_fields)})
            SELECT asset_id,session_date,{selected_fields}
              FROM logical_bar
             ORDER BY asset_id,session_date
            """
        )
        with self._engine.connect() as connection:
            _set_statement_timeout(connection, _MARKET_TIMEOUT_MS)
            rows = (
                connection.execution_options(stream_results=True)
                .execute(
                    statement,
                    {
                        "dataset": dataset_publication_id,
                        "asset_ids": list(asset_ids),
                        "coverage_start": coverage_start,
                        "coverage_end": coverage_end,
                    },
                )
                .mappings()
                .yield_per(batch_rows)
            )
            yield from rows


def load_adjusted_open_rows(
    connection: Connection,
    *,
    dataset_publication_id: UUID,
    asset_ids: tuple[UUID, ...],
    coverage_start: date,
    coverage_end: date,
) -> tuple[RowMapping, ...]:
    """Load adjusted opens through the canonical bounded overlay resolver."""

    if not asset_ids or coverage_start > coverage_end:
        raise ValueError("Adjusted-open request identity is invalid")
    _set_statement_timeout(connection, _MARKET_TIMEOUT_MS)
    return tuple(
        connection.execute(
            _ADJUSTED_OPEN_INPUT,
            {
                "dataset": dataset_publication_id,
                "asset_ids": list(asset_ids),
                "coverage_start": coverage_start,
                "coverage_end": coverage_end,
            },
        ).mappings()
    )


def logical_daily_bar_statements() -> tuple[TextClause, TextClause, TextClause]:
    """Expose immutable statements for query-plan integration tests."""

    return _HISTORY_START, _MARKET_INPUT, _ADJUSTED_OPEN_INPUT
