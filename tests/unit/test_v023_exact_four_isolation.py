from __future__ import annotations

import json
from pathlib import Path


def test_exact_four_assumptions_are_frozen_as_legacy_replay_only() -> None:
    root = Path.cwd()
    policy = json.loads(
        (root / "v0.23/policies/exact_four_legacy_isolation.v1.json").read_text(
            encoding="utf-8"
        )
    )

    assert policy["modern_policy"] == "selected_security_set_cardinality_is_not_fixed"
    assert all((root / item).is_file() for item in policy["legacy_paths"])
    assert policy["legacy_import_exception"] == (
        "src/style_rotation/runtime/legacy_compat_runtime.py"
    )

    modern_sources = tuple(
        path
        for source_root in policy["modern_runtime_roots"]
        for path in (root / source_root).rglob("*.py")
        if path.as_posix().replace(root.as_posix() + "/", "")
        != policy["legacy_import_exception"]
    )
    forbidden = (
        "CANDIDATE_SYMBOLS = (\"IWF\", \"IWD\", \"IWO\", \"IWN\")",
        "requires exactly four candidate assets",
        "Rank IC requires exactly four candidate ETF values",
    )
    assert not any(
        token in path.read_text(encoding="utf-8")
        for path in modern_sources
        for token in forbidden
    )
