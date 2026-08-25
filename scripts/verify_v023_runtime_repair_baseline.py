from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "v0.23" / "evidence" / "runtime-repair-baseline.v0.23.0.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return document


def verify() -> dict[str, object]:
    manifest = _load(MANIFEST)
    failures: list[str] = []
    for frozen in manifest["immutable_files"]:
        path = ROOT / frozen["path"]
        if not path.is_file():
            failures.append(f"missing:{frozen['path']}")
            continue
        if path.stat().st_size != frozen["bytes"]:
            failures.append(f"size:{frozen['path']}")
        if _sha256(path) != frozen["sha256"]:
            failures.append(f"sha256:{frozen['path']}")

    processing = _load(ROOT / manifest["catalog_inventory"]["processing_catalog"])
    nodes = processing["nodes"]
    stage_counts: dict[str, int] = {}
    for node in nodes:
        stage = str(node["stage_no"])
        stage_counts[stage] = stage_counts.get(stage, 0) + 1
    observed_processing = {
        "nodes": len(nodes),
        "outputs": sum(len(node["output_features"]) for node in nodes),
        "implementation_keys": len({node["implementation_key"] for node in nodes}),
        "stage_counts": stage_counts,
        "full_recompute_nodes": sum(
            node["execution_contract"]["execution_mode"] == "full_recompute" for node in nodes
        ),
        "checkpoint_none_nodes": sum(
            node["execution_contract"]["checkpoint_contract"] == "none" for node in nodes
        ),
    }
    if observed_processing != manifest["catalog_inventory"]["processing"]:
        failures.append("processing_inventory")

    families: set[str] = set()
    for relative in manifest["catalog_inventory"]["aggregation_catalogs"]:
        families.update(family["family_key"] for family in _load(ROOT / relative)["families"])
    if sorted(families) != manifest["catalog_inventory"]["aggregation_families"]:
        failures.append("aggregation_inventory")

    m4 = _load(ROOT / "v0.22/m4/parity-evidence.v0.22.0.json")
    m5 = _load(ROOT / "v0.22/m5/model-parity-evidence.v0.22.0.json")
    product = _load(ROOT / "v0.22/m5/strategy-defense-product-parity-evidence.v0.22.0.json")
    summaries = {
        "m4": m4["summary"],
        "m5": m5["summary"],
        "strategy_defense_product": product["summary"],
    }
    if summaries != manifest["oracle_summaries"]:
        failures.append("oracle_summaries")

    return {
        "passed": not failures,
        "failures": failures,
        "processing": observed_processing,
        "aggregation_families": sorted(families),
    }


def main() -> int:
    result = verify()
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
