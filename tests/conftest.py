"""Explicit historical fixtures; the default test runtime remains the active release."""

import json
from pathlib import Path

import pytest


@pytest.fixture
def frozen_v024_runtime(monkeypatch, tmp_path):
    """Exercise historical code against its frozen contract, without changing the repo pointer."""
    from style_rotation.catalog.products import current_product_registry
    from style_rotation.catalog.research_methods import current_research_method_registry
    from style_rotation.config import current_release
    from style_rotation.config.runtime_release import runtime_contract_release
    from style_rotation.config.settings import get_settings
    from style_rotation.factor.library_catalog import load_factor_registry

    root = Path(__file__).resolve().parents[1]
    pointer = json.loads((root / "reports/v0.25/d6-previous-release-pointer.json").read_bytes())
    (tmp_path / "current_release.json").write_text(json.dumps(pointer), encoding="utf-8")
    monkeypatch.setattr(current_release, "files", lambda package: tmp_path)
    monkeypatch.delenv("STYLE_ROTATION_CANDIDATE_MANIFEST", raising=False)
    caches = (
        current_release.current_release_manifest,
        runtime_contract_release,
        get_settings,
        load_factor_registry,
        current_product_registry,
        current_research_method_registry,
    )
    for cached in caches:
        cached.cache_clear()
    yield
    for cached in caches:
        cached.cache_clear()
