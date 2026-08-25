from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from pathlib import Path


def _copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="Build exact20 WP5 portable release bundle")
    parser.add_argument("--project-root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--bundle-root",
        type=Path,
        default=Path("artifacts/releases/etf_exact20_v1"),
    )
    args = parser.parse_args()
    root = args.project_root.resolve()
    bundle = (root / args.bundle_root).resolve()
    bundle.mkdir(parents=True, exist_ok=True)

    raw_root = root / "v0.23/artifacts/etf_exact20_raw_wp1"
    canonical_root = root / "v0.23/artifacts/etf_exact20_canonical_wp2"
    batch = json.loads((raw_root / "batch.v1.json").read_text(encoding="utf-8"))
    canonical = json.loads(
        (canonical_root / "canonical-manifest.v1.json").read_text(encoding="utf-8")
    )
    if len(batch["snapshots"]) != 20 or len(canonical["partitions"]) != 20:
        raise ValueError("bundle requires exact 20 active Raw and Canonical objects")

    fixed_files = (
        "v0.23/manifests/us_etf_exact20_v1.json",
        "v0.23/evidence/etf_qqq_rsp_identity.20260824.json",
        "v0.23/evidence/etf_exact20_wp4_staging_closure.20260824.json",
        "v0.23/evidence/etf_exact20_wp5_actor_invariance.20260824.json",
        "v0.23/evidence/etf_exact20_wp5_formal_preflight.20260824.json",
        "v0.23/artifacts/etf_exact20_raw_wp1/batch.v1.json",
        "v0.23/artifacts/etf_exact20_raw_wp1/verification.v1.json",
        "v0.23/artifacts/etf_exact20_raw_wp1/staging-ledger.json",
        "v0.23/artifacts/etf_exact20_canonical_wp2/canonical-manifest.v1.json",
        "v0.23/artifacts/etf_exact20_canonical_wp2/actions.json",
        "v0.23/artifacts/etf_exact20_canonical_wp2/old5-reconciliation.v1.json",
        "v0.23/artifacts/etf_exact20_canonical_wp2/verification.v1.json",
        "v0.23/artifacts/etf_exact20_quality_wp3/quality.v1.json",
        "v0.23/artifacts/etf_exact20_quality_wp3/verification.v1.json",
        "v0.23/artifacts/etf_exact20_quality_wp3/version-diff.v1.json",
        "v0.23/artifacts/etf_exact20_quality_wp3/xnys-calendar.v1.json",
        "migrations/versions/20260824_149_v023_cohort_admission_performance.py",
        "scripts/v023_publish_etf_exact20_wp4.py",
        "scripts/v023_import_etf_exact20_wp5_bundle.py",
        "src/style_rotation/v023/etf_exact20_environment.py",
        "src/style_rotation/v023/etf_runtime_guard.py",
        "src/style_rotation/v022/evaluation_cohort.py",
        "src/style_rotation/v022/cohort_runtime_contract.py",
        "src/style_rotation/v022/data_seed_import.py",
        "src/style_rotation/v022/dataset_gate.py",
        "src/style_rotation/v022/historical_universe.py",
        "src/style_rotation/data/bundle.py",
        "src/style_rotation/lineage/service.py",
    )
    for relative in fixed_files:
        _copy(root / relative, bundle / relative)
    for item in batch["snapshots"]:
        relative = f"v0.23/artifacts/etf_exact20_raw_wp1/{item['payload_path']}"
        _copy(root / relative, bundle / relative)
    for item in canonical["partitions"]:
        relative = f"v0.23/artifacts/etf_exact20_canonical_wp2/{item['path']}"
        _copy(root / relative, bundle / relative)

    graph = {
        "contract_version": "v0.23.etf_exact20_release_dependency_graph.v1",
        "edges": [
            ["raw_batch", "canonical_dataset"],
            ["identity", "canonical_dataset"],
            ["cleaning", "canonical_dataset"],
            ["calendar", "canonical_dataset"],
            ["canonical_dataset", "quality_report"],
            ["quality_report", "dataset_gate"],
            ["identity", "historical_universe"],
            ["dataset_gate", "weekly_cohort"],
            ["historical_universe", "weekly_cohort"],
            ["dataset_gate", "monthly_cohort"],
            ["historical_universe", "monthly_cohort"],
            ["weekly_cohort", "weekly_runtime_mask"],
            ["monthly_cohort", "monthly_runtime_mask"],
            ["weekly_runtime_mask", "registry_0.23.4"],
            ["monthly_runtime_mask", "registry_0.23.4"],
        ],
        "locked_fingerprints": {
            "raw": "5844f075613a3f99dba03f1db3fdfab9942261d6b661379ad9a97f1f682b2bc2",
            "canonical": "94b9395ebe4d683df2830d4c88341b7954196ca585e06ca7922515bd7aa74d90",
            "quality": "b9a7b0718025922de5adfca3f863ebd080b4caef7bb1de1b0b7bedbee7c1a71b",
        },
    }
    graph_path = bundle / "release/dependency-graph.v1.json"
    graph_path.parent.mkdir(parents=True, exist_ok=True)
    graph_path.write_text(json.dumps(graph, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    inventory_path = bundle / "release/object-inventory.v1.json"
    objects = []
    for path in sorted(item for item in bundle.rglob("*") if item.is_file()):
        if path == inventory_path:
            continue
        relative = path.relative_to(bundle).as_posix()
        objects.append(
            {"path": relative, "byte_count": path.stat().st_size, "sha256": _sha256(path)}
        )
    inventory = {
        "contract_version": "v0.23.etf_exact20_release_inventory.v1",
        "object_count": len(objects),
        "total_byte_count": sum(item["byte_count"] for item in objects),
        "objects": objects,
    }
    inventory_path.write_text(
        json.dumps(inventory, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(json.dumps({"bundle": str(bundle), **inventory}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
