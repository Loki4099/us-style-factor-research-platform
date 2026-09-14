from __future__ import annotations

import json
from collections import Counter
from functools import lru_cache
from pathlib import Path

from style_rotation.config.runtime_release import runtime_contract_release
from style_rotation.factor.library_contracts import AssetType, FactorRegistry

FACTOR_REGISTRY_PATH = Path(__file__).resolve().parents[3] / "v0.24/registries/factors.v0.24.0.json"


@lru_cache(maxsize=1)
def load_factor_registry() -> FactorRegistry:
    """Load the only active Factor contract.

    v0.24 deliberately reads the checked-in registry instead of rebuilding formulas
    from Python or consulting a historical processing catalog. Pydantic validation
    verifies every definition, pack reference, identity axis, and fingerprint.
    """

    document = json.loads(
        runtime_contract_release().component_path("factors").read_text(encoding="utf-8")
    )
    return FactorRegistry.model_validate(document)


def lint_factor_registry(registry: FactorRegistry | None = None) -> dict[str, object]:
    document = registry or load_factor_registry()
    namespace_counts = Counter(item.namespace for item in document.definitions)
    checks = {
        "unique_definition_ids": len({item.definition_id for item in document.definitions})
        == len(document.definitions),
        "definitions_present": bool(document.definitions),
        "security_identity": all(
            item.entity_axis == "security_panel"
            for item in document.definitions
            if item.namespace != "context"
        ),
        "pack_references_complete": all(
            set(pack.ordered_definition_ids)
            <= {item.definition_id for item in document.definitions}
            for pack in document.feature_packs
        ),
        "qlib_vwap_absent": not any("VWAP" in item.definition_id for item in document.definitions),
        "all_active_materializable": all(
            item.status.definition_status == "active"
            and item.status.computability_status == "materializable"
            for item in document.definitions
        ),
        "usage_profile_neutral_definitions": (
            document.governance.formula_usage == "usage_profile_neutral"
            and document.materialization_contract.usage_profiles
            == ("research_backtest", "production_current")
        ),
        "availability_is_not_hard_coded": (
            document.governance.data_availability_claims == "forbidden"
        ),
    }
    return {
        "status": "passed" if all(checks.values()) else "failed",
        "checks": checks,
        "counts": dict(sorted(namespace_counts.items())),
        "definition_count": len(document.definitions),
        "operator_count": len(document.operator_registry),
        "feature_pack_count": len(document.feature_packs),
        "registry_fingerprint": document.fingerprint,
    }


__all__ = [
    "AssetType",
    "FACTOR_REGISTRY_PATH",
    "lint_factor_registry",
    "load_factor_registry",
]
