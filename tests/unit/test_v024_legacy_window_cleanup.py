from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_active_runtime_has_no_fixed_2007_or_fixed_warmup_gate() -> None:
    compilation = (ROOT / "src/style_rotation/experiment/compilation.py").read_text(
        encoding="utf-8"
    )
    acceptance = (ROOT / "src/style_rotation/data/acceptance.py").read_text(
        encoding="utf-8"
    )
    workspace = (ROOT / "frontend/src/pages/ResearchWorkspacePage.tsx").read_text(
        encoding="utf-8"
    )

    assert "year_2007" not in compilation
    assert "full_cycle_2007" not in compilation
    assert "warmup_observations" not in compilation
    assert "must_cover_session" not in acceptance
    assert "2007-" not in workspace


def test_earliest_complete_is_the_only_default_window_rule() -> None:
    registry = json.loads(
        (ROOT / "v0.24/registries/research_methods.v0.24.0.json").read_text(
            encoding="utf-8"
        )
    )

    assert registry["experiment_window_policy"]["default_choice_rule"] == (
        "earliest_complete"
    )


def test_obsolete_eligibility_snapshot_runtime_is_deleted() -> None:
    assert not (ROOT / "src/style_rotation/catalog/eligibility.py").exists()
    assert not (ROOT / "src/style_rotation/data/models.py").exists()
