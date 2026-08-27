from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

import pandas as pd
from sqlalchemy import Engine, text

REFERENCE_MARKET_FIELDS = frozenset(
    {"open_raw", "high_raw", "low_raw", "close_raw", "close_adj", "volume_raw"}
)


@dataclass(frozen=True, slots=True)
class ReferenceMarketBinding:
    input_key: str
    dataset_publication_id: UUID
    asset_id: UUID
    source_field: str

    def __post_init__(self) -> None:
        if "." not in self.input_key:
            raise ValueError("Reference market input key must include its subject")
        if self.source_field not in REFERENCE_MARKET_FIELDS:
            raise ValueError(f"unsupported reference market field: {self.source_field}")


def load_reference_market_inputs(
    engine: Engine,
    *,
    bindings: tuple[ReferenceMarketBinding, ...],
    coverage_start: str,
    coverage_end: str,
) -> dict[str, pd.Series]:
    if len({item.input_key for item in bindings}) != len(bindings):
        raise ValueError("Reference market input bindings must have unique input keys")
    outputs: dict[str, pd.Series] = {}
    with engine.connect() as connection:
        for binding in bindings:
            # source_field is validated against a closed whitelist before it enters SQL.
            rows = connection.execute(
                text(
                    f"""
                    SELECT asset_id,session_date,{binding.source_field} AS value
                      FROM data.daily_bar
                     WHERE dataset_publication_id=:dataset
                       AND asset_id=:asset
                       AND session_date BETWEEN :coverage_start AND :coverage_end
                     ORDER BY session_date
                    """
                ),
                {
                    "dataset": binding.dataset_publication_id,
                    "asset": binding.asset_id,
                    "coverage_start": coverage_start,
                    "coverage_end": coverage_end,
                },
            ).mappings()
            frame = pd.DataFrame(rows)
            if frame.empty:
                raise ValueError(f"Reference market input has no rows: {binding.input_key}")
            index = pd.MultiIndex.from_arrays(
                [
                    frame["asset_id"].astype(str),
                    pd.to_datetime(frame["session_date"]),
                ],
                names=["asset_id", "session_date"],
            )
            values = pd.Series(
                pd.to_numeric(frame["value"], errors="coerce").to_numpy(dtype="float64"),
                index=index,
                name=binding.input_key,
            )
            if values.index.has_duplicates:
                raise ValueError(
                    f"Reference market input has duplicate sessions: {binding.input_key}"
                )
            outputs[binding.input_key] = values
    return outputs
