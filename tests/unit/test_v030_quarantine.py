import uuid
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from style_rotation.data.baseline import ResearchAssetStateRow
from style_rotation.data.ingestion.quarantine import ResearchQuarantine, quarantine_states
from style_rotation.experiment.execution_constraints import (
    ExecutionConstraintIndex,
    can_enter,
    can_exit,
    has_frozen_evidence,
)


def fixture():
    sid = uuid.uuid4()
    state = ResearchAssetStateRow(sid, uuid.uuid4(), date(2026, 1, 1), date(2026, 10, 1))
    decision = ResearchQuarantine(
        sid, date(2026, 7, 1), datetime(2026, 9, 30, tzinfo=UTC), ("raw-snapshot:verified",)
    )
    return state, decision


def test_quarantine_preserves_history_membership_and_existing_execution_rules():
    state, decision = fixture()
    rows = quarantine_states((state,), (decision,), reconstructed_history=True)
    assert rows[0].effective_to == decision.starts_on
    assert rows[0].is_tradable and rows[0].has_usable_market_data
    assert rows[1].is_member
    assert not rows[1].has_usable_market_data
    index = ExecutionConstraintIndex({str(state.security_sid): rows}, {}, {}, None, None)
    assert can_enter(index, str(state.security_sid), date(2026, 6, 30))
    assert not can_enter(index, str(state.security_sid), date(2026, 7, 1))
    assert not can_exit(index, str(state.security_sid), date(2026, 7, 1))
    assert has_frozen_evidence(index, str(state.security_sid), date(2026, 7, 1))
    assert quarantine_states(rows, (decision,), reconstructed_history=True) == rows


def test_quarantine_requires_retrospective_disclosure_and_identity():
    state, decision = fixture()
    with pytest.raises(ValueError, match="retrospective"):
        quarantine_states((state,), (decision,), reconstructed_history=False)
    with pytest.raises(ValueError, match="state_missing"):
        quarantine_states((), (decision,), reconstructed_history=True)
    with pytest.raises(ValueError, match="duplicate"):
        quarantine_states((state,), (decision, decision), reconstructed_history=True)


def test_release_records_degraded_quality_and_does_not_mutate_caller(monkeypatch):
    from style_rotation.data.ingestion.quarantine import publish_quarantined_research_pool

    state, decision = fixture()
    repository = SimpleNamespace(
        _engine=SimpleNamespace(url=SimpleNamespace(database="style_rotation_v030_candidate")),
        publish_research_asset_pool=lambda **kwargs: kwargs,
    )
    from unittest.mock import MagicMock

    repository._engine.connect = MagicMock()
    monkeypatch.setattr(
        "style_rotation.data.ingestion.gaps.assess_release_gaps",
        lambda *args: {"blocked": [], "quarantined": [], "outside_release_scope": []},
    )
    disclosure = {"original": True}
    result = publish_quarantined_research_pool(
        repository,
        decisions=(decision,),
        universe_definition_id=uuid.uuid4(),
        asset_states=(state,),
        coverage_start=date(2026, 1, 1),
        coverage_end=date(2026, 9, 30),
        knowledge_cutoff_at=decision.observed_at,
        disclosure_document=disclosure,
    )
    assert result["disclosure_document"]["research_data_quality"] == "degraded"
    assert disclosure == {"original": True}
    assert result["disclosure_document"]["quarantines"][0]["observed_at"] == str(
        decision.observed_at
    )


def test_release_gap_assessment_requires_real_quarantine_state():
    from style_rotation.data.ingestion.gaps import classify_release_gaps

    state, decision = fixture()
    rows = [
        dict(subject_key=str(state.security_sid), session_date=date(2026, 7, 1)),
        dict(subject_key=str(uuid.uuid4()), session_date=date(2026, 7, 1)),
    ]
    result = classify_release_gaps(rows, (state,))
    assert len(result["blocked"]) == 1
    assert len(result["outside_release_scope"]) == 1
    projected = quarantine_states((state,), (decision,), reconstructed_history=True)
    result = classify_release_gaps(rows, projected)
    assert not result["blocked"]
    assert len(result["quarantined"]) == 1
    # An ended membership interval does not prove that a holding was sold.
    result = classify_release_gaps(rows, (projected[0],))
    assert len(result["blocked"]) == 1
