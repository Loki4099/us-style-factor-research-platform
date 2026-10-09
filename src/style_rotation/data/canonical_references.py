"""Publication-side market reference bindings to the same asset-owned histories."""

from uuid import NAMESPACE_URL, uuid5

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolDatasetBinding, AssetPoolService
from style_rotation.data.baseline import DatasetAssessment, V024BaselineRepository
from style_rotation.data.unified import UnifiedAssetData


def market_reference_subjects(pool):
    from style_rotation.experiment.market_environment import resolve_market_execution_environment
    from style_rotation.factor.library_catalog import load_factor_registry

    environment = resolve_market_execution_environment(pool.runtime_scope())
    result = {environment.benchmark_dataset_role: environment.benchmark_subject_security_key}
    for binding in pool.bindings:
        if binding.dataset_key != "market_daily_bar" or binding.dataset_role in {
            "valuation_market",
            *result,
        }:
            continue
        subjects = {
            item.subject_security_key
            for item in load_factor_registry().input_contract.input_bindings
            if item.dataset_role == binding.dataset_role and item.subject_security_key
        }
        if len(subjects) != 1:
            raise ValueError("reference_role_subject_ambiguous:" + binding.dataset_role)
        result[binding.dataset_role] = subjects.pop()
    return result


def canonical_reference_targets(engine, pool):
    """Pure target resolution shared by publication and completion checks."""
    result = {}
    for role, subject in market_reference_subjects(pool).items():
        prior = pool.binding(role)
        with engine.connect() as c:
            rows = list(
                c.execute(
                    text("""SELECT h.dataset_revision_id, r.revision_fingerprint,
                r.coverage_start,r.coverage_end,r.knowledge_cutoff_at,q.quality_assessment_id
                FROM catalog.security s JOIN catalog.listing l USING(security_sid)
                JOIN data.asset_dimension_head h USING(listing_sid)
                JOIN data.dataset_revision r USING(dataset_revision_id)
                JOIN LATERAL (SELECT quality_assessment_id FROM data.dataset_quality_assessment
                    WHERE dataset_revision_id=h.dataset_revision_id AND admission_status='passed'
                    AND blocker_count=0 ORDER BY assessed_at DESC LIMIT 1) q ON true
                WHERE s.security_key=:subject AND h.dimension_key='market_daily_bar'"""),
                    dict(subject=subject),
                ).mappings()
            )
        if len(rows) != 1:
            raise ValueError("canonical_reference_requires_unique_qualified_history:" + subject)
        row = rows[0]
        result[role] = AssetPoolDatasetBinding(
            role,
            prior.data_category,
            prior.dataset_key,
            row["dataset_revision_id"],
            row["revision_fingerprint"],
            row["quality_assessment_id"],
            row["coverage_start"],
            row["coverage_end"],
            row["knowledge_cutoff_at"],
        )
    return result


def canonical_reference_bindings(engine, data_root, pool):
    """Pin at publication, never resolve moving heads during an experiment."""
    assets = UnifiedAssetData(engine, data_root, historical_assembly=True)
    pools = AssetPoolService(engine)
    repository = V024BaselineRepository(engine)
    result = {}
    targets = canonical_reference_targets(engine, pool)
    for role, subject in market_reference_subjects(pool).items():
        prior = pool.binding(role)
        with engine.connect() as c:
            heads = list(
                c.execute(
                    text("""SELECT h.listing_sid,h.dataset_revision_id
                FROM catalog.security s JOIN catalog.listing l USING(security_sid)
                JOIN data.asset_dimension_head h USING(listing_sid)
                WHERE s.security_key=:key AND h.dimension_key='market_daily_bar'"""),
                    dict(key=subject),
                ).mappings()
            )
        if len(heads) != 1:
            raise ValueError("canonical_reference_requires_unique_asset_history:" + subject)
        head = heads[0]
        if head["dataset_revision_id"] != targets[role].dataset_revision_id:
            raise ValueError("canonical_reference_head_changed")
        if head["dataset_revision_id"] == prior.dataset_revision_id:
            result[role] = prior
            continue
        ref = assets.reference(
            head["listing_sid"], "market_daily_bar", revision_id=head["dataset_revision_id"]
        )
        frame = assets.read(ref)
        old = pools.load_dataset(
            pool,
            role=role,
            data_root=data_root,
            enforce_asset_state=False,
            reference_security_key=subject,
        )
        if not set(old.session_date) <= set(frame.session_date):
            raise ValueError("canonical_reference_history_missing:" + subject)
        with engine.connect() as c:
            quality = c.scalar(
                text("""SELECT quality_assessment_id FROM data.dataset_quality_assessment
                WHERE dataset_revision_id=:id AND admission_status='passed' AND blocker_count=0
                ORDER BY assessed_at DESC LIMIT 1"""),
                dict(id=ref.dataset_revision_id),
            )
        if quality is None:
            raise ValueError("canonical_reference_not_qualified:" + subject)
        identity = sha256_hexdigest(
            dict(
                policy="canonical_asset_reference.v1",
                revision=ref.dataset_revision_id,
                quality=quality,
                role=role,
            )
        )
        assessment = DatasetAssessment(
            uuid5(NAMESPACE_URL, identity),
            ref.dataset_revision_id,
            "research_backtest",
            "canonical_asset_reference.v1",
            identity,
            "passed",
            0,
            dict(accepted_asset_quality=str(quality)),
            dict(subject=subject, shared_asset_head=True),
            ref.knowledge_cutoff_at,
        )
        repository.record_dataset_assessment(assessment)
        result[role] = AssetPoolDatasetBinding(
            role,
            prior.data_category,
            prior.dataset_key,
            ref.dataset_revision_id,
            ref.revision_fingerprint,
            assessment.quality_assessment_id,
            frame.session_date.min().date(),
            frame.session_date.max().date(),
            ref.knowledge_cutoff_at,
        )
    return result
