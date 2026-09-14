from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from style_rotation.experiment.compilation import ExperimentCompilationError, ExperimentCompiler
from style_rotation.factor.input import factor_runtime_start
from style_rotation.factor.library_contracts import FactorRegistry, HistoryContract

ROOT = Path(__file__).resolve().parents[2]


def test_candidate_process_uses_one_release_without_activating_current():
    code = """
from style_rotation.config.runtime_release import runtime_contract_release
from style_rotation.config.current_release import current_release_manifest
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.catalog.products import current_product_registry
from style_rotation.catalog.research_methods import current_research_method_registry
from style_rotation.api.app import create_app
assert runtime_contract_release().manifest.contract_version == '0.25.0'
assert current_release_manifest().system_version == '0.24.0'
assert load_factor_registry().contract_version == '0.25.0'
assert current_product_registry().contract_version == '0.25.0'
assert current_research_method_registry().contract_version == '0.25.0'
try:
    create_app()
except ValueError as error:
    assert str(error) == 'candidate_api_requires_explicit_isolated_composition'
else:
    raise AssertionError('candidate reached default live database composition')
"""
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT / "src"),
        "STYLE_ROTATION_CANDIDATE_MANIFEST": str(ROOT / "v0.25/contract_release.v0.25.0.json"),
    }
    subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=env, check=True, capture_output=True, text=True
    )


def test_natr_first_ready_and_partition_history_are_distinct():
    registry = FactorRegistry.model_validate_json(
        (ROOT / "v0.25/registries/factors.v0.25.0.json").read_bytes()
    )
    factor = next(d for d in registry.definitions if d.definition_id == "core.normalized_atr.w20")
    assert factor.history.required_history_sessions == 19
    assert factor.history.input_history_sessions == 20
    sessions = pd.bdate_range("2024-01-01", periods=60)
    assert (
        factor_runtime_start(
            sessions,
            computation_start=sessions[40].date(),
            definitions=(factor,),
            registry=registry,
        )
        == sessions[20].date()
    )
    old = {"required_history_sessions": 20, "required_calendar_history": None}
    assert HistoryContract.model_validate(old).model_dump(mode="json") == old


def test_original_factor_definitions_preserve_their_serialized_identity():
    old = json.loads((ROOT / "v0.24/registries/factors.v0.24.0.json").read_bytes())
    new = FactorRegistry.model_validate_json(
        (ROOT / "v0.25/registries/factors.v0.25.0.json").read_bytes()
    )
    by_id = {d.definition_id: d.model_dump(mode="json") for d in new.definitions}
    for definition in old["definitions"]:
        assert by_id[definition["definition_id"]] == definition


def test_production_stateless_score_uses_current_warm_window_and_rejects_stale():
    compiler = object.__new__(ExperimentCompiler)

    def choice(year, end):
        return SimpleNamespace(
            window=SimpleNamespace(
                first_decision_session=date(year, 1, 31), result_end_session=end
            ),
            configuration_coverage_end=date(2026, 9, 11),
            choice_id=str(year),
            is_default=year == 2013,
        )

    stale = choice(2013, date(2013, 12, 30))
    recent = choice(2026, date(2026, 9, 11))
    resolved = SimpleNamespace(
        pool=SimpleNamespace(profile="production_current"),
        model_requests=(SimpleNamespace(family_key="flat_equal_weight_mean"),),
    )
    compiler._window_choices = lambda _: (stale, recent)
    assert compiler._select_window_choice(resolved, window_choice_id=None) is recent
    compiler._window_choices = lambda _: (stale,)
    with pytest.raises(ExperimentCompilationError, match="does_not_reach_current"):
        compiler._select_window_choice(resolved, window_choice_id=None)
