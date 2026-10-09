"""Rebind already admitted complete references even when the market date is unchanged."""

from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.baseline import (
    DatasetAssessment,
    ResearchAssetBinding,
    ResearchAssetStateRow,
    V024BaselineRepository,
)


def reference_replacements(old, current):
    """Short rolling sources cannot replace a complete historical reference."""
    roles = {b.dataset_role: b for b in current.bindings}
    return {
        b.dataset_role: roles[b.dataset_role]
        for b in old.bindings
        if b.dataset_role != "valuation_market"
        and b.dataset_role in roles
        and roles[b.dataset_role].dataset_revision_id != b.dataset_revision_id
        and roles[b.dataset_role].coverage_start <= b.coverage_start
        and roles[b.dataset_role].coverage_end >= b.coverage_end
    }


def pending_reference_replacements(engine, old, current):
    from sqlalchemy import text

    candidates = reference_replacements(old, current)
    if engine.url.database == "style_rotation_v030_candidate":
        previous, source = old.binding("valuation_market"), current.binding("valuation_market")
        if previous.dataset_revision_id != source.dataset_revision_id:
            candidates["valuation_market"] = source

    ids = {b.dataset_revision_id for b in old.bindings} | {
        b.dataset_revision_id for b in candidates.values()
    }
    with engine.connect() as c:
        known = dict(
            c.execute(
                text(
                    "SELECT dataset_revision_id,knowledge_cutoff_at FROM data.dataset_revision "
                    "WHERE dataset_revision_id=ANY(CAST(:ids AS uuid[]))"
                ),
                dict(ids=list(ids)),
            ).all()
        )
    replacements = {
        role: source
        for role, source in candidates.items()
        if role == "valuation_market"
        or known[source.dataset_revision_id] > known[old.binding(role).dataset_revision_id]
    }

    if engine.url.database == "style_rotation_v030_candidate":
        from style_rotation.data.canonical_references import canonical_reference_targets

        for role, target in canonical_reference_targets(engine, old).items():
            replacements.pop(role, None)
            if target.dataset_revision_id != old.binding(role).dataset_revision_id:
                replacements[role] = target
    return replacements


def publication_knowledge_cutoff(old, current, replacements):
    """A publication cannot precede any of the exact datasets it binds."""
    sources = [replacements.get(b.dataset_role, b) for b in old.bindings]
    return max(
        old.knowledge_cutoff_at,
        current.knowledge_cutoff_at,
        *(b.knowledge_cutoff_at for b in sources),
    )


def rebind_complete_references(engine, old, current, *, data_root=None):
    replacements = pending_reference_replacements(engine, old, current)
    if data_root is not None:
        from style_rotation.data.canonical_references import canonical_reference_bindings

        canonical = canonical_reference_bindings(engine, data_root, old)
        for role, binding in canonical.items():
            replacements.pop(role, None)
            if binding.dataset_revision_id != old.binding(role).dataset_revision_id:
                replacements[role] = binding
    from style_rotation.data.listing_identity import canonical_states

    states = canonical_states(engine, old.asset_states)
    cutoff = publication_knowledge_cutoff(old, current, replacements)
    if not replacements and states == old.asset_states and cutoff == old.knowledge_cutoff_at:
        return dict(status="already_current", through=str(old.coverage_end))
    repo = V024BaselineRepository(engine)
    now = datetime.now(UTC)
    bindings = []
    for previous in old.bindings:
        source = replacements.get(previous.dataset_role)
        if source is None:
            bindings.append(
                ResearchAssetBinding(
                    previous.dataset_role,
                    previous.data_category,
                    previous.dataset_key,
                    previous.dataset_revision_id,
                    previous.quality_assessment_id,
                )
            )
            continue
        identity = sha256_hexdigest(
            dict(
                policy="shared_complete_reference_v1",
                revision=source.dataset_revision_id,
                accepted_quality=source.quality_assessment_id,
            )
        )
        assessment = DatasetAssessment(
            uuid5(NAMESPACE_URL, identity),
            source.dataset_revision_id,
            "research_backtest",
            "shared_complete_reference_v1",
            identity,
            "passed",
            0,
            {"accepted_source_quality": str(source.quality_assessment_id)},
            {"reused_admitted_complete_reference": True},
            cutoff,
        )
        repo.record_dataset_assessment(assessment)
        bindings.append(
            ResearchAssetBinding(
                previous.dataset_role,
                previous.data_category,
                previous.dataset_key,
                source.dataset_revision_id,
                assessment.quality_assessment_id,
            )
        )
    publication = repo.publish_research_asset_pool(
        universe_definition_id=old.universe_definition_id,
        membership_revision_id=old.membership_revision_id,
        bindings=tuple(bindings),
        asset_states=tuple(
            ResearchAssetStateRow(
                **{key: getattr(state, key) for key in ResearchAssetStateRow.__dataclass_fields__}
            )
            for state in states
        ),
        knowledge_cutoff_at=cutoff,
        coverage_start=old.coverage_start,
        coverage_end=old.coverage_end,
        disclosure_document={
            "predecessor_pool": str(old.asset_pool_revision_id),
            "shared_reference_rebindings": sorted(replacements),
            "canonical_listing_identities": True,
        },
        activation_channel=old.activation_channel,
    )
    repo.compare_and_swap_asset_pool_head(
        usage_profile="research_backtest",
        activation_channel=old.activation_channel,
        asset_pool_revision_id=publication.asset_pool_revision_id,
        expected_generation=old.head_generation,
        activated_at=now,
    )
    return dict(
        status="references_rebound",
        through=str(old.coverage_end),
        roles=sorted(replacements),
        revision=str(publication.asset_pool_revision_id),
    )
