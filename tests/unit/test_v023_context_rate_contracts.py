from __future__ import annotations

from pathlib import Path

from style_rotation.data.contracts import DataContractsCatalog


def test_context_rate_contracts_are_additive_and_source_explicit() -> None:
    catalog = DataContractsCatalog.model_validate_json(
        Path("v0.23/catalogs/context_rate_data_contracts.v0.23.0.json").read_text(
            encoding="utf-8"
        )
    )

    assert catalog.catalog_version == "0.23.0"
    assert {item.key for item in catalog.series} == {"dgs10_daily", "dgs2_daily"}
    assert {item.version.provider_series_key for item in catalog.series} == {"DGS10", "DGS2"}
    assert catalog.cleaning[0].configuration["synthetic_fill"] is False
