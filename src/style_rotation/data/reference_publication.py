"""Independent reference facts survive price releases without faked coverage."""

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.baseline import ResearchAssetBinding


def preserve_references(engine, channel, bindings):
    managed = {b.dataset_role for b in bindings}
    pools = AssetPoolService(engine)
    heads = [
        h
        for h in pools.list_active()
        if h.profile == "production_current" and h.activation_channel == channel
    ]
    if not heads:
        return bindings
    current = pools.resolve(profile="production_current", activation_channel=channel)
    return list(bindings) + [
        ResearchAssetBinding(
            b.dataset_role,
            b.data_category,
            b.dataset_key,
            b.dataset_revision_id,
            b.quality_assessment_id,
        )
        for b in current.bindings
        if b.dataset_role not in managed
    ]


def independent_reference_binding(repository, prior, current, *, complete=True):
    """Reference coverage does not constrain unrelated market publication."""
    from datetime import UTC, datetime
    from uuid import NAMESPACE_URL, uuid5

    from style_rotation.core.canonical import sha256_hexdigest
    from style_rotation.data.baseline import DatasetAssessment

    source = next((b for b in current.bindings if b.dataset_role == prior.dataset_role), None)
    if source is None or (
        complete
        and (
            source.coverage_start > prior.coverage_start or source.coverage_end < prior.coverage_end
        )
    ):
        source = prior
    identity = sha256_hexdigest(
        dict(policy="independent_reference.v1", revision=source.dataset_revision_id)
    )
    assessment = DatasetAssessment(
        uuid5(NAMESPACE_URL, identity),
        source.dataset_revision_id,
        "research_backtest",
        "independent_reference.v1",
        identity,
        "passed",
        0,
        {"accepted_source_quality": str(source.quality_assessment_id)},
        {"actual_coverage_end": str(source.coverage_end)},
        datetime.now(UTC),
    )
    repository.record_dataset_assessment(assessment)
    return ResearchAssetBinding(
        source.dataset_role,
        source.data_category,
        source.dataset_key,
        source.dataset_revision_id,
        assessment.quality_assessment_id,
    )
