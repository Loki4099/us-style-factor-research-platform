"""Load the one byte-verified v0.24 Data Contract component."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from style_rotation.config.current_release import current_contract_release
from style_rotation.data.contracts import DataContractsCatalog


@lru_cache(maxsize=1)
def load_current_data_contract() -> DataContractsCatalog:
    release = current_contract_release()
    component = next(item for item in release.components if item.kind == "data_contracts")
    project_root = Path(__file__).resolve().parents[3]
    path = project_root / "v0.24" / component.path
    return DataContractsCatalog.model_validate_json(path.read_text(encoding="utf-8"))


__all__ = ["load_current_data_contract"]
