from __future__ import annotations

from pathlib import Path

from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.v023.context_reference_assets import _REFERENCE_ASSETS


def test_context_market_contract_is_reference_only_and_additive() -> None:
    catalog = DataContractsCatalog.model_validate_json(
        Path("v0.23/catalogs/context_market_data_contracts.v0.23.1.json").read_text(
            encoding="utf-8"
        )
    )

    assert catalog.series[0].key == "us_market_reference_daily"
    assert catalog.series[0].subject_type == "reference_series"
    assert catalog.cleaning == []
    assert _REFERENCE_ASSETS == (
        {
            "asset_key": "vix",
            "name": "Cboe Volatility Index",
            "asset_type": "index",
            "status": "active",
            "vendor_symbol": "^VIX",
            "tradability": "reference_only",
        },
    )
