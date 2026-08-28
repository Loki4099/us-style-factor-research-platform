from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_current_runtime_inventory_covers_all_live_entrypoints(tmp_path: Path) -> None:
    output = tmp_path / "inventory.json"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "audit_current_runtime_inventory.py"),
            "--output",
            str(output),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    inventory = json.loads(output.read_text(encoding="utf-8"))
    entrypoints = inventory["python"]["entrypoints"]
    assert set(entrypoints) == {
        "api",
        "cli",
        "suite-worker",
        "asset-export-worker",
        "product-worker",
        "gc-worker",
        "processing-diagnostic-worker",
        "daily-refresh-worker",
    }
    assert entrypoints["api"]["module"] == "style_rotation.api.app"
    assert any(route["path"] == "/api/v2/health" for route in inventory["python"]["api_routes"])
    assert "frontend/src/App.tsx" in inventory["frontend"]["reachable_files"]
    assert "workspace-v022" not in inventory["frontend"]["routes"]
    assert inventory["scope"]["classification_note"].startswith("Unreachable items")
    assert len(inventory["source_tree_fingerprint"]) == 64
    assert inventory["artifact_filesystem"]["root"] == "artifacts"
    assert inventory["artifact_filesystem"]["classification_note"].startswith("Filesystem size")
    assert inventory["python"]["compatibility_adapters"] == []
