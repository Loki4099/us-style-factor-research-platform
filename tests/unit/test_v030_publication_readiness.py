from dataclasses import replace
from datetime import timedelta

import pytest

from style_rotation.data import publication_readiness as readiness
from style_rotation.data.asset_status import canonical_intervals, merge_status_facts
from tests.unit.test_v030_asset_availability import KNOWN, interval, status
from tests.unit.test_v030_unified_eligibility import D


def test_new_observation_reuses_complete_semantics_and_split_intervals():
    old = status((interval(D[0], D[3]),))
    newer = replace(
        old,
        knowledge_cutoff=KNOWN + timedelta(days=2),
        intervals=(
            replace(old.intervals[0], effective_to=D[1], observed_at=KNOWN + timedelta(days=1)),
            replace(old.intervals[0], effective_from=D[1], observed_at=KNOWN + timedelta(days=1)),
        ),
    )
    assert merge_status_facts(old, newer) == canonical_intervals(old.intervals)


def test_new_coverage_earlier_evidence_and_new_reason_are_material():
    old = status((interval(D[0], D[3]),))
    for changed in (
        replace(old.intervals[0], effective_to=D[4]),
        replace(old.intervals[0], observed_at=KNOWN - timedelta(days=1)),
        replace(
            old.intervals[0], reason_codes=("new_review",), observed_at=KNOWN + timedelta(days=1)
        ),
    ):
        assert (
            merge_status_facts(
                old, replace(old, knowledge_cutoff=KNOWN + timedelta(days=2), intervals=(changed,))
            )
            != old.intervals
        )


def test_actual_conflicts_and_unreviewed_recovery_still_rejected():
    old = status((interval(D[0], D[3]),))
    with pytest.raises(ValueError, match="source_conflict"):
        merge_status_facts(
            old, replace(old, intervals=(replace(old.intervals[0], is_tradable=False),))
        )
    blocked = status((interval(D[0], D[3], quarantined=True),))
    with pytest.raises(ValueError, match="recovery_requires_review"):
        merge_status_facts(blocked, status((interval(D[3], D[4]),)))


def test_gate_scopes_and_generation_fence(monkeypatch):
    row = dict(
        scope_key="us",
        channels=["us_prices"],
        securities=["SPY"],
        state="publishing",
        fence=1,
        failure_code=None,
    )
    monkeypatch.setattr(readiness, "generations", lambda engine: {"us": row})
    readiness.require_stable(None, {"us": row}, {"cn_prices"}, {"CN"})
    with pytest.raises(readiness.PublicationNotReady):
        readiness.require_stable(None, {"us": row}, {"cn_prices"}, {"SPY"})
    ready = {**row, "state": "ready"}
    monkeypatch.setattr(readiness, "generations", lambda engine: {"us": ready})
    readiness.require_stable(None, {"us": ready}, {"us_prices"}, set())
    with pytest.raises(readiness.PublicationNotReady):
        readiness.require_stable(None, {"us": {**ready, "fence": 0}}, {"us_prices"}, set())


@pytest.mark.parametrize("changed", [False, True])
def test_running_guard_waits_for_publication_then_compares_facts(monkeypatch, changed):
    from types import SimpleNamespace
    from style_rotation.runtime.pipeline_worker import PipelineWorker
    from style_rotation.core.canonical import sha256_hexdigest
    from style_rotation.product import run_revision
    calls=[]
    old={"facts":"before"}
    def current(*args,**kwargs):
        calls.append(kwargs["scope_cache"])
        if len(calls)==1:
            kwargs["scope_cache"]["reuse_probe"] = "same_guard"
        else:
            assert kwargs["scope_cache"]["reuse_probe"] == "same_guard"
            assert calls[0] is calls[1]
        if len(calls)==1:
            raise readiness.PublicationNotReady("data_publication_not_ready:fixture")
        return {"facts":"after"} if changed else old
    monkeypatch.setattr(run_revision,"candidate_inputs",current)
    binding=SimpleNamespace(product_key="p",product_version_id="v",configuration={})
    waits=[]
    worker=object.__new__(PipelineWorker)
    worker.engine=None
    worker.stop=SimpleNamespace(is_set=lambda:False,wait=lambda seconds:waits.append(seconds))
    worker.app=SimpleNamespace(state=SimpleNamespace(product_recommendations=SimpleNamespace(_binding=lambda key:binding)))
    assert worker.binding_is_current(binding,sha256_hexdigest(old)) is (not changed)
    assert len(calls)==2 and waits==[1]
