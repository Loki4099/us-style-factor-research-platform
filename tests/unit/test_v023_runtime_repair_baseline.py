from __future__ import annotations

import importlib.util
from pathlib import Path


def test_frozen_runtime_repair_baseline_is_intact() -> None:
    root = Path(__file__).resolve().parents[2]
    script = root / "scripts" / "verify_v023_runtime_repair_baseline.py"
    spec = importlib.util.spec_from_file_location("verify_v023_runtime_repair_baseline", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    result = module.verify()

    assert result["passed"] is True
    assert result["failures"] == []
