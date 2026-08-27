from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import numpy as np
import pandas as pd
from sqlalchemy import Engine, text

from style_rotation.factor.reference_input_adapter import REFERENCE_MARKET_FIELDS


@dataclass(frozen=True, slots=True)
class ContextMarketBinding:
    input_key: str
    dataset_publication_id: UUID
    asset_id: UUID
    source_field: str

    def __post_init__(self) -> None:
        if self.source_field not in REFERENCE_MARKET_FIELDS:
            raise ValueError(f"unsupported Context market field: {self.source_field}")


@dataclass(frozen=True, slots=True)
class ContextRateBinding:
    input_key: str
    dataset_publication_id: UUID
    series_key: str


@dataclass(frozen=True, slots=True)
class ContextInputBatch:
    inputs: dict[str, pd.Series]
    session_count: int
    eligible_asset_count: int
    coverage_start: pd.Timestamp
    coverage_end: pd.Timestamp


def load_context_input_batch(
    engine: Engine,
    *,
    calendar_artifact_id: UUID,
    market_bindings: tuple[ContextMarketBinding, ...],
    rate_bindings: tuple[ContextRateBinding, ...],
    eligible_dataset_publication_id: UUID,
    evaluation_cohort_version_id: UUID,
    coverage_start: str,
    coverage_end: str,
) -> ContextInputBatch:
    input_keys = [item.input_key for item in market_bindings]
    input_keys.extend(item.input_key for item in rate_bindings)
    if len(input_keys) != len(set(input_keys)):
        raise ValueError("Context reference input keys must be unique")
    with engine.connect() as connection:
        session_rows = connection.execute(
            text(
                "SELECT session.session_date FROM catalog.calendar_session session "
                "JOIN catalog.calendar_version version ON "
                "version.calendar_version_id=session.calendar_version_id "
                "WHERE version.artifact_id=:artifact_id AND "
                "session.session_date BETWEEN :coverage_start AND :coverage_end "
                "ORDER BY session.session_date"
            ),
            {
                "artifact_id": calendar_artifact_id,
                "coverage_start": coverage_start,
                "coverage_end": coverage_end,
            },
        ).scalars()
        sessions = pd.DatetimeIndex(tuple(session_rows), name="session_date")
        if sessions.empty:
            raise ValueError("Context calendar has no sessions in requested coverage")

        inputs: dict[str, pd.Series] = {}
        for market_binding in market_bindings:
            rows = connection.execute(
                text(
                    f"SELECT session_date,{market_binding.source_field} AS value "
                    "FROM data.daily_bar WHERE dataset_publication_id=:dataset "
                    "AND asset_id=:asset AND session_date BETWEEN :coverage_start "
                    "AND :coverage_end ORDER BY session_date"
                ),
                {
                    "dataset": market_binding.dataset_publication_id,
                    "asset": market_binding.asset_id,
                    "coverage_start": coverage_start,
                    "coverage_end": coverage_end,
                },
            ).mappings()
            inputs[market_binding.input_key] = _context_series(pd.DataFrame(rows), sessions)

        for rate_binding in rate_bindings:
            rows = connection.execute(
                text(
                    "SELECT observation_date AS session_date,annual_rate_percent AS value "
                    "FROM data.rate_observation WHERE dataset_publication_id=:dataset "
                    "AND series_key=:series_key AND observation_date BETWEEN :coverage_start "
                    "AND :coverage_end ORDER BY observation_date"
                ),
                {
                    "dataset": rate_binding.dataset_publication_id,
                    "series_key": rate_binding.series_key,
                    "coverage_start": coverage_start,
                    "coverage_end": coverage_end,
                },
            ).mappings()
            inputs[rate_binding.input_key] = _context_series(pd.DataFrame(rows), sessions)

        eligible_rows = connection.execute(
            text(
                """
                WITH returns AS (
                  SELECT bar.asset_id,bar.session_date,bar.close_adj,
                         ln(bar.close_adj / lag(bar.close_adj) OVER (
                           PARTITION BY bar.asset_id ORDER BY bar.session_date
                         )) AS log_return_1d
                    FROM data.daily_bar bar
                   WHERE bar.dataset_publication_id=:dataset
                     AND bar.session_date BETWEEN :coverage_start AND :coverage_end
                )
                SELECT returns.asset_id,returns.session_date,returns.close_adj,
                       returns.log_return_1d
                  FROM returns
                  JOIN catalog.security security ON security.legacy_asset_id=returns.asset_id
                  JOIN experiment.v022_cohort_eligibility_interval eligibility
                    ON eligibility.evaluation_cohort_version_id=:cohort
                   AND eligibility.security_id=security.security_id
                   AND returns.session_date BETWEEN
                       eligibility.effective_start AND eligibility.effective_end
                 WHERE eligibility.is_selectable
                 ORDER BY returns.asset_id,returns.session_date
                """
            ),
            {
                "dataset": eligible_dataset_publication_id,
                "cohort": evaluation_cohort_version_id,
                "coverage_start": coverage_start,
                "coverage_end": coverage_end,
            },
        ).mappings()
        eligible = pd.DataFrame(eligible_rows)
    if eligible.empty:
        raise ValueError("PIT eligible universe has no selectable observations")
    panel = _eligible_panel(eligible)
    inputs.update(panel)
    return ContextInputBatch(
        inputs=inputs,
        session_count=len(sessions),
        eligible_asset_count=eligible["asset_id"].nunique(),
        coverage_start=sessions.min(),
        coverage_end=sessions.max(),
    )


def _context_series(frame: pd.DataFrame, sessions: pd.DatetimeIndex) -> pd.Series:
    if frame.empty:
        values = pd.Series(np.nan, index=sessions, dtype="float64")
    else:
        normalized = frame.copy()
        normalized["session_date"] = pd.to_datetime(normalized["session_date"])
        if normalized["session_date"].duplicated().any():
            raise ValueError("Context reference input has duplicate sessions")
        values = pd.Series(
            pd.to_numeric(normalized["value"], errors="coerce").to_numpy(dtype="float64"),
            index=pd.DatetimeIndex(normalized["session_date"], name="session_date"),
        ).reindex(sessions)
    index = pd.MultiIndex.from_arrays(
        [np.repeat("__context__", len(sessions)), sessions],
        names=["asset_id", "session_date"],
    )
    return pd.Series(values.to_numpy(dtype="float64"), index=index, dtype="float64")


def _eligible_panel(frame: pd.DataFrame) -> dict[str, pd.Series]:
    normalized = frame.copy()
    normalized["asset_id"] = normalized["asset_id"].astype(str)
    normalized["session_date"] = pd.to_datetime(normalized["session_date"])
    if normalized.duplicated(["asset_id", "session_date"]).any():
        raise ValueError("PIT eligible universe has duplicate asset/session rows")
    normalized = normalized.sort_values(["asset_id", "session_date"])
    index = pd.MultiIndex.from_frame(
        normalized[["asset_id", "session_date"]], names=["asset_id", "session_date"]
    )
    return {
        "eligible_universe.close_adj": pd.Series(
            pd.to_numeric(normalized["close_adj"], errors="coerce").to_numpy(dtype="float64"),
            index=index,
        ),
        "eligible_universe.log_return_1d": pd.Series(
            pd.to_numeric(normalized["log_return_1d"], errors="coerce").to_numpy(
                dtype="float64"
            ),
            index=index,
        ),
    }
