"""Prepare reviewable activation/rollback files after all 15 UI products pass."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    audit = json.loads((ROOT / "reports/v0.26/s6-product-matrix.json").read_bytes())
    plan = json.loads((ROOT / "v0.26/inventory/s6-deployment-plan.json").read_bytes())
    expected = {item["product_key"] for item in plan["items"]}
    assert len(expected) == 15
    assert audit["status"] == "passed"
    assert {item["product_key"] for item in audit["items"]} == expected
    assert all(item["status"] == "verified" for item in audit["items"])
    manifest_path = "v0.26/contracts/contract_release.v0.26.0.json"
    digest = hashlib.sha256((ROOT / manifest_path).read_bytes()).hexdigest()
    pointer_path = ROOT / "src/style_rotation/config/current_release.json"
    activation_path = ROOT / "deployment/active-runtime.json"
    pointer = json.loads(pointer_path.read_bytes())
    activation = json.loads(activation_path.read_bytes())
    assert pointer["system_version"] == "0.25.0"
    assert Path(activation["checkout"]).resolve() == ROOT
    output = ROOT / "reports/v0.26/s6-runtime"
    assert (output / "asset-data.copied").is_file()
    assert (output / "product-evidence.copied").is_file()
    recovery = ROOT / "reports/v0.26/s6-recovery"
    recovery.mkdir(exist_ok=True)
    for source, name in (
        (pointer_path, "current_release.before.json"),
        (activation_path, "active-runtime.before.json"),
    ):
        backup = recovery / name
        if backup.exists():
            assert backup.read_bytes() == source.read_bytes(), "rollback_source_changed"
        else:
            backup.write_bytes(source.read_bytes())
    pointer.update(
        active_instance_started_at=datetime.now(UTC).isoformat(),
        contract_release={"manifest_path": manifest_path, "manifest_sha256": digest},
        database_transition="v026_verified_database_active",
        display_version="v0.26",
        release_key="MigratoryBird-v0.26",
        system_version="0.26.0",
        workspace_epoch="MigratoryBird-v0.26",
    )
    activation.update(
        activated_at=pointer["active_instance_started_at"],
        predecessor_release="MigratoryBird-v0.25",
        database_url=activation["database_url"].rsplit("/", 1)[0] + "/style_rotation_v026_s6",
        output_root=str(output),
        release_sha256=digest,
        status="active",
    )
    for name, document in (
        ("current_release.next.json", pointer),
        ("active-runtime.next.json", activation),
    ):
        (recovery / name).write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(
        json.dumps(
            {
                "status": "prepared_not_activated",
                "release_sha256": digest,
                "verified_products": len(expected),
            }
        )
    )


if __name__ == "__main__":
    main()
