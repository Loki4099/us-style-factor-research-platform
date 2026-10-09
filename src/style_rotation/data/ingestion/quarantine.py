"""Explicit research-only quarantine; never synthesizes prices or membership exits."""

from dataclasses import dataclass, replace
from datetime import date, datetime
from uuid import UUID

from style_rotation.data.baseline import ResearchAssetStateRow


@dataclass(frozen=True)
class ResearchQuarantine:
    security_sid: UUID
    starts_on: date
    observed_at: datetime
    evidence: tuple[str, ...]


def quarantine_states(
    states: tuple[ResearchAssetStateRow, ...],
    decisions: tuple[ResearchQuarantine, ...],
    *,
    reconstructed_history: bool,
) -> tuple[ResearchAssetStateRow, ...]:
    """Preserve history and freeze exposure from the first missing session onward.

    Decisions remain explicit and revision-pinned. Retrospective reconstruction
    must be disclosed; this is not an assertion of historical availability.
    Recovery requires a new reviewed release, never an automatic single-price reset.
    """
    by_security = {d.security_sid: d for d in decisions}
    if len(by_security) != len(decisions):
        raise ValueError("duplicate_quarantine_decision")
    for decision in decisions:
        if not decision.evidence or decision.observed_at.utcoffset() is None:
            raise ValueError("quarantine_requires_dated_evidence")
        if decision.starts_on < decision.observed_at.date() and not reconstructed_history:
            raise ValueError("retrospective_quarantine_requires_disclosure")
        if not any(s.security_sid == decision.security_sid for s in states):
            raise ValueError("quarantine_security_state_missing")
    result = []
    for state in states:
        decision = by_security.get(state.security_sid)
        if decision is None or state.effective_to <= decision.starts_on:
            result.append(state)
            continue
        boundary = max(state.effective_from, decision.starts_on)
        if state.effective_from < boundary:
            result.append(replace(state, effective_to=boundary))
        result.append(
            replace(
                state,
                effective_from=boundary,
                has_usable_market_data=False,
                is_tradable=False,
                reason_codes=tuple(sorted(set(state.reason_codes) | {"research_data_quarantine"})),
                valuation_state="research_quarantine_carry_last_legal_close",
            )
        )
    return tuple(result)


def publish_quarantined_research_pool(repository, *, decisions, **publication):
    """Publish an explicitly disclosed candidate revision, without activating its head."""
    import json
    from dataclasses import asdict
    from datetime import timedelta

    if repository._engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("quarantine_requires_candidate_database")
    if not decisions:
        raise ValueError("quarantine_decision_required")
    for decision in decisions:
        cursor = max(decision.starts_on, publication["coverage_start"])
        end = publication["coverage_end"] + timedelta(days=1)
        if cursor >= end:
            raise ValueError("quarantine_outside_release_coverage")
        for state in sorted(publication["asset_states"], key=lambda s: s.effective_from):
            if state.security_sid != decision.security_sid or state.effective_to <= cursor:
                continue
            if state.effective_from > cursor:
                break
            cursor = state.effective_to
        if cursor < end:
            raise ValueError("quarantine_requires_holding_state_through_release_end")
    cutoff = publication["knowledge_cutoff_at"]
    if any(d.observed_at > cutoff for d in decisions):
        raise ValueError("quarantine_evidence_after_release_cutoff")
    publication["asset_states"] = quarantine_states(
        publication["asset_states"],
        decisions,
        reconstructed_history=True,
    )
    from style_rotation.data.ingestion.gaps import assess_release_gaps

    with repository._engine.connect() as connection:
        assessment = assess_release_gaps(
            connection,
            publication["universe_definition_id"],
            publication["coverage_start"],
            publication["coverage_end"],
            publication["asset_states"],
        )
    if assessment["blocked"]:
        raise ValueError(f"research_unresolved_release_gaps:{len(assessment['blocked'])}")
    publication["disclosure_document"] = {
        **publication["disclosure_document"],
        "research_data_quality": "degraded",
        "source_gap_assessment": assessment,
        "quarantine_policy": "freeze_without_synthetic_fill_v1",
        "historical_knowledge": "retrospective_reconstruction",
        "quarantines": json.loads(json.dumps([asdict(d) for d in decisions], default=str)),
        "valuation_limitation": "frozen_exposure_is_not_a_current_mark_to_market_price",
    }
    return repository.publish_research_asset_pool(**publication)
