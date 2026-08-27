import uuid

from style_rotation.runtime.execution_context import asset_context_class
from style_rotation.runtime.graph import AssetContextSnapshot


def _snapshot(*instrument_types: str, selection_group: str | None = None) -> AssetContextSnapshot:
    document = {
        "contract_version": "v0.22.0",
        "selection_kind": "explicit_security_selection",
        "asset_context_key": "explicit_test",
        "asset_registry_release_id": str(uuid.uuid4()),
        "asset_registry_artifact_id": str(uuid.uuid4()),
        "asset_registry_catalog_version": "0.22.1",
        "explicit_asset_selection_id": str(uuid.uuid4()),
        "explicit_asset_selection_artifact_id": str(uuid.uuid4()),
        "selection_group": selection_group or "fund",
        "members": [
            {
                "ordinal": ordinal,
                "security_id": str(uuid.uuid4()),
                "security_key": f"asset_{ordinal}",
                "instrument_type": instrument_type,
            }
            for ordinal, instrument_type in enumerate(instrument_types)
        ],
    }
    return AssetContextSnapshot.model_validate(document)


def test_explicit_fund_context_is_etf() -> None:
    assert asset_context_class(_snapshot("ETF", "ETF")) == "etf"


def test_explicit_stock_context_is_large_cap() -> None:
    assert asset_context_class(
        _snapshot("Common Stock", "ADR", selection_group="stock")
    ) == "large_cap"
