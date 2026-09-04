from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.rates import parse_fred_rate_payload

CATALOG = DataContractsCatalog.model_validate_json(
    Path("v0.24/catalogs/data_contracts.v0.24.0.json").read_text(encoding="utf-8")
)


def test_fred_rate_output_exactly_matches_the_unique_dataset_schema() -> None:
    frame = parse_fred_rate_payload(
        b"observation_date,DGS3MO\n2026-07-29,\n2026-07-30,4.25\n",
        series_key="dgs3mo_daily",
        provider_series_id="DGS3MO",
    ).reset_index()
    contract = next(item for item in CATALOG.datasets if item.key == "reference_rate_observation")

    assert list(frame.columns) == [field.name for field in contract.fields]
    assert frame["observation_date"].tolist() == [
        pd.Timestamp("2026-07-29"),
        pd.Timestamp("2026-07-30"),
    ]
    assert frame["available_date"].tolist() == [
        pd.Timestamp("2026-07-30"),
        pd.Timestamp("2026-07-31"),
    ]
    assert pd.isna(frame.loc[0, "annual_rate_percent"])
    assert frame.loc[1, "annual_rate_percent"] == 4.25


def test_fred_rate_parser_fails_closed_on_duplicate_or_invalid_rows() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        parse_fred_rate_payload(
            b"DATE,DGS2\n2026-07-30,4.0\n2026-07-30,4.1\n",
            series_key="dgs2",
            provider_series_id="DGS2",
        )
    with pytest.raises(ValueError, match="greater than -100"):
        parse_fred_rate_payload(
            b"DATE,DGS10\n2026-07-30,-100\n",
            series_key="dgs10",
            provider_series_id="DGS10",
        )
