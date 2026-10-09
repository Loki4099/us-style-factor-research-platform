"""Regression cases for QA-OBS-01, independent of a database or source fetch."""
import copy
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("observation_acceptance", Path(__file__).with_name("observation_acceptance.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
assess = module.assess_observation


def pair():
    before = {"compute_attempts": 10, "counts": {
        "data.source_snapshot": 100, "product.recommendation": 15,
        "product.rolling_backtest": 15, "ops.product_run": 15},
        "prices": [["asset", "price-v1"]], "status": [["asset", "status-v1"]],
        "pools": [["pool", "release-v1"]]}
    after = copy.deepcopy(before)
    after["counts"]["data.source_snapshot"] += 1
    return before, after


@pytest.mark.parametrize("release_changed", [False, True])
def test_observation_can_reuse_or_publish_evidence(release_changed):
    before, after = pair()
    if release_changed:
        after["pools"] = [["pool", "release-v2"]]
    result = assess(before, after, recommendations_current=True, backtests_current=True)
    assert result["passed"] is True
    assert result["new_source_release"] is release_changed
    assert result["failure_reasons"] == []


@pytest.mark.parametrize("field", ["prices", "status"])
def test_real_fact_change_is_not_unchanged_reuse(field):
    before, after = pair()
    after[field][0][1] = "changed-fact"
    result = assess(before, after, recommendations_current=True, backtests_current=True)
    assert result["passed"] is False
    assert "facts_changed_requires_separate_validation" in result["failure_reasons"]


@pytest.mark.parametrize("field", module.PRODUCT_COUNTS)
@pytest.mark.parametrize("delta", [-1, 1])
def test_changed_product_results_fail(field, delta):
    before, after = pair()
    after["counts"][field] += delta
    result = assess(before, after, recommendations_current=True, backtests_current=True)
    assert result["passed"] is False
    assert "effective_compute_or_outputs_changed" in result["failure_reasons"]


def test_recompute_without_new_output_still_fails():
    before, after = pair()
    after["compute_attempts"] += 1
    assert not assess(before, after, recommendations_current=True, backtests_current=True)["passed"]


@pytest.mark.parametrize("delta", [0, -1])
def test_no_new_raw_observation_fails_even_with_new_release(delta):
    before, after = pair()
    after["counts"]["data.source_snapshot"] = before["counts"]["data.source_snapshot"] + delta
    after["pools"] = [["pool", "release-v2"]]
    result = assess(before, after, recommendations_current=True, backtests_current=True)
    assert result["passed"] is False
    assert "no_new_raw_observation" in result["failure_reasons"]


@pytest.mark.parametrize("recommendations,backtests", [(False, True), (True, False), (False, False), (None, True)])
def test_non_current_products_fail(recommendations, backtests):
    before, after = pair()
    assert not assess(before, after, recommendations_current=recommendations, backtests_current=backtests)["passed"]


def test_missing_evidence_is_not_success():
    before, after = pair()
    del after["prices"]
    with pytest.raises(KeyError):
        assess(before, after, recommendations_current=True, backtests_current=True)
