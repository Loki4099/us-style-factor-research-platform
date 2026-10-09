from dataclasses import replace
from uuid import UUID

import pytest

from style_rotation.data.asset_status import _document, _reference, merge_status_sources
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.experiment.unified_eligibility import resolve_investment_eligibility
from tests.unit.test_v030_asset_availability import KNOWN, Assets, interval, status
from tests.unit.test_v030_unified_eligibility import A, D


def test_evidence_round_trip_and_disjoint_current_observation():
    old = status((interval(stop=D[3]),))
    current = replace(status((interval(D[5], D[6]),)), source_revision_id=UUID(int=32))
    assert _reference(_document(old)) == old
    assert merge_status_sources((old, current)) == (old.intervals[0], current.intervals[0])
    assert merge_status_sources((current, old)) == merge_status_sources((old, current))


def test_status_conflicts_and_quarantine_cannot_be_overridden_by_positive_quote():
    old = status((interval(stop=D[2]), interval(D[2], D[3], quarantined=True)))
    overlapping = status((interval(D[2]),))
    with pytest.raises(ValueError, match="source_conflict"):
        merge_status_sources((old, overlapping))
    future = status((interval(D[5]),))
    with pytest.raises(ValueError, match="recovery_requires_review"):
        merge_status_sources((old, future))
    # Publication is also forbidden from embedding an unreviewed recovery itself.
    with pytest.raises(ValueError, match="recovery_requires_review"):
        merge_status_sources((replace(old, intervals=old.intervals + future.intervals),))


def test_eligibility_omitted_statuses_reads_independent_asset_entry(monkeypatch):
    assets = Assets()
    monkeypatch.setattr(assets, "status_reference", lambda sid: status(), raising=False)
    selected = InvestmentScope("manual_members", security_sids=(A,)).timeline(
        None, start=D[0], end=D[-1]
    )
    result = resolve_investment_eligibility(
        assets,
        selected,
        known_at=KNOWN,
        sessions=D,
        factor_history_sessions=2,
        model_readiness_sessions=0,
    )
    assert result.qualification.timeline.start_qualified[2]

    def missing(sid):
        raise LookupError("asset_status_head_missing")

    monkeypatch.setattr(assets, "status_reference", missing)
    result = resolve_investment_eligibility(
        assets,
        selected,
        known_at=KNOWN,
        sessions=D,
        factor_history_sessions=2,
        model_readiness_sessions=0,
    )
    assert not any(result.qualification.timeline.start_qualified)
    assert result.asset_inputs[0].unknown_trading_sessions == D

    def broken(sid):
        raise LookupError("corrupt_source")

    monkeypatch.setattr(assets, "status_reference", broken)
    with pytest.raises(LookupError, match="corrupt_source"):
        resolve_investment_eligibility(
            assets,
            selected,
            known_at=KNOWN,
            sessions=D,
            factor_history_sessions=2,
            model_readiness_sessions=0,
        )
