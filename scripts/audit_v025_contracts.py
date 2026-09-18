"""Compare the frozen v0.24 release with the sole v0.25 candidate; no DB writes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from style_rotation.config.contract_release import load_contract_release


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    manifests = {v: root / v / f"contract_release.{v}.0.json" for v in ("v0.24", "v0.25")}
    docs = {}
    for version, path in manifests.items():
        release = load_contract_release(path)
        docs[version] = {
            c.kind: json.loads((path.parent / c.path).read_bytes()) for c in release.components
        }
    components = {}
    for kind in docs["v0.24"]:
        old, new = docs["v0.24"][kind], docs["v0.25"][kind]
        components[kind] = {
            "retained_root_sections": sorted(k for k in old if old[k] == new.get(k)),
            "changed_root_sections": sorted(k for k in old if k in new and old[k] != new[k]),
            "added_root_sections": sorted(new.keys() - old.keys()),
            "removed_root_sections": sorted(old.keys() - new.keys()),
        }
    report = {
        "status": "canonical_five_component_contracts_validated_not_product_release_acceptance",
        "release_sha256": {
            v: hashlib.sha256(p.read_bytes()).hexdigest() for v, p in manifests.items()
        },
        "components": components,
        "policy_explanation": "v0.25/FINAL_CONTRACT.md",
        "contract_finalized": True,
        "pending_business_decisions": [],
        "confirmed_business_decisions": [
            {
                "key": "holding_buffer_eligibility_basis",
                "v024_contract": "actual_pretrade_holdings",
                "v025_implementation": "previous_cross_sectional_base_selection",
                "status": "user_confirmed_previous_cross_sectional_selection_timing_independent",
            }
        ],
        "production_release_activated": False,
        "product_frontend_acceptance_completed": False,
    }
    target = root / "reports/v0.25/unified-contract-audit.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "status": report["status"],
                "report": str(target),
                "candidate_sha256": report["release_sha256"]["v0.25"],
            }
        )
    )


if __name__ == "__main__":
    main()
