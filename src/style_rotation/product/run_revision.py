"""Candidate-only immutable recommendation revisions and head compare-and-swap."""

import json
from contextlib import contextmanager
from uuid import NAMESPACE_URL, uuid4, uuid5

from sqlalchemy import text

from style_rotation.core.canonical import canonicalize, sha256_hexdigest


class CandidateSnapshot(dict):
    """Batch-only facts plus a non-semantic publication consistency token."""

    def __init__(self, document, boundary):
        super().__init__(document)
        self.publication_boundary = boundary


def candidate_inputs(engine, *, unified=False, configuration=None, snapshot=None, scope_cache=None):
    """Stable dependency envelope, including all asset-owned heads in unified mode."""
    from style_rotation.data.publication_readiness import generations, require_stable

    boundary = generations(engine) if unified else {}
    scope = None
    if scope_cache is not None and scope_cache.get("publication_generations") != boundary:
        scope_cache.clear()
        scope_cache["publication_generations"] = boundary
    if unified and configuration is not None:
        key = sha256_hexdigest(configuration)
        if scope_cache is not None and key in scope_cache:
            scope = scope_cache[key]
        else:
            scope = _configured_scope(engine, configuration, cache=scope_cache)
            if scope_cache is not None:
                scope_cache[key] = scope
    if scope is not None:
        require_stable(engine, boundary, scope[0], scope[1])
        if not isinstance(snapshot, CandidateSnapshot) or snapshot.publication_boundary != boundary:
            snapshot = None
    with engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
        rows = (
            snapshot["heads"]
            if snapshot is not None
            else c.execute(
                text(
                    "SELECT usage_profile,activation_channel,asset_pool_revision_id "
                    "FROM data.asset_pool_head ORDER BY 1,2"
                )
            ).all()
        )
        dimensions = {}
        if unified:
            for key, query in {
                "prices": (
                    "SELECT listing_sid,dimension_key,dataset_revision_id "
                    "FROM data.asset_dimension_head ORDER BY 1,2"
                ),
                "members": (
                    "SELECT universe_definition_id,membership_revision_id "
                    "FROM data.universe_membership_head ORDER BY 1"
                ),
                "distributions": (
                    "SELECT r.parent_security_sid,r.child_security_sid,r.event_key,r.fingerprint "
                    "FROM data.security_distribution_head h JOIN "
                    "data.security_distribution_revision r USING(event_key,revision_id) ORDER BY 1,3"
                ),
                "status": (
                    "SELECT security_sid,status_revision_id FROM data.asset_status_head ORDER BY 1"
                ),
            }.items():
                dimensions[key] = (
                    list(snapshot[key])
                    if snapshot is not None
                    else [tuple(str(v) for v in row) for row in c.execute(text(query))]
                )
        if scope is not None:
            channels, securities, universes, links, roles = scope
            rows = [r for r in rows if r[0] == "research_backtest" and r[1] in channels]
            from style_rotation.data.asset_pool import AssetPoolService
            from style_rotation.experiment.compatibility_dependencies import (
                compatibility_dependencies,
            )

            pools = AssetPoolService(engine)
            compatibility = []
            for r in rows:
                saved = (scope_cache or {}).get(("channel", r[1]))
                pool = saved[0] if saved and str(saved[0].asset_pool_revision_id) == str(r[2]) else (
                    pools.resolve(profile=r[0], activation_channel=r[1], asset_pool_revision_id=r[2])
                )
                compatibility.append(compatibility_dependencies(
                    pool, securities=securities, roles=roles[r[1]]))
            dimensions["compatibility"] = compatibility
            dimensions["compatibility"] = canonicalize(dimensions["compatibility"])
            rows = []
            catalog = list(
                c.execute(
                    text(
                        "SELECT security_sid,security_key,instrument_family FROM catalog.security "
                        "WHERE security_sid=ANY(CAST(:ids AS uuid[])) ORDER BY security_sid"
                    ),
                    dict(ids=sorted(securities)),
                )
            )
            listings = list(
                c.execute(
                    text(
                        "SELECT security_sid,listing_sid,marke"
                        "t_key,venue_mic,currency,calendar_key,"
                        "valid_from,valid_to FROM catalog.listing "
                        "WHERE security_sid=ANY(CAST(:ids AS uui"
                        "d[])) ORDER BY security_sid,listing_sid"
                    ),
                    dict(ids=sorted(securities)),
                )
            )
            listed = {str(r[1]) for r in listings}
            dimensions["prices"] = [r for r in dimensions["prices"] if r[0] in listed]
            dimensions["status"] = [r for r in dimensions["status"] if r[0] in securities]
            dimensions["distributions"] = [r for r in dimensions["distributions"] if r[0] in securities]
            dimensions["members"] = [r for r in dimensions["members"] if r[0] in universes]
            dimensions["asset_catalog"] = [tuple(str(v) for v in r) for r in catalog]
            dimensions["listing_catalog"] = [tuple(str(v) for v in r) for r in listings]
            for name, query in {
                "lifecycle": (
                    "SELECT lifecycle_event_id,evidence_fingerprint,"
                    "(known_at<=now() AND effective_session<=CURRENT_DATE "
                    "AND last_trading_session<CURRENT_DATE) FROM catalog.security_lifecycle_event "
                    "WHERE security_sid=ANY(CAST(:ids AS uuid[])) ORDER BY 1"
                ),
                "listing_transitions": (
                    "SELECT security_sid,from_listing_sid,to_listing_sid,effective_from,"
                    "known_at,source_snapshot_id FROM catalog.listing_transition "
                    "WHERE security_sid=ANY(CAST(:ids AS uuid[])) ORDER BY 1,4,2"
                ),
            }.items():
                dimensions[name] = [
                    tuple(str(v) for v in row)
                    for row in c.execute(text(query), dict(ids=sorted(securities)))
                ]
            dimensions["scope"] = sorted(securities)
            dimensions["identity_links"] = [tuple(str(v) for v in r) for r in links]
    if scope is not None:
        require_stable(engine, boundary, scope[0], scope[1])
    document = dict(
        policy=(
            "candidate_scoped_inputs_v6_actual_dependencies"
            if scope is not None
            else "candidate_unified_inputs_v3_price_history"
            if unified
            else "candidate_compatibility_inputs_v1"
        ),
        heads=[tuple(str(v) for v in r) for r in rows],
        **dimensions,
    )
    if unified and configuration is None:
        # A batch snapshot is usable only while its complete publication boundary
        # remains unchanged. It never carries a token into computation identity.
        after = generations(engine)
        return CandidateSnapshot(document, boundary if after == boundary else None)
    return document


@contextmanager
def product_execution(engine, binding):
    """A live database session owns execution; process death releases it automatically."""
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("product_revision_requires_candidate")
    key = f"product-execution:{binding.product_version_id}"
    with engine.connect() as lease:
        acquired = lease.scalar(
            text("SELECT pg_try_advisory_lock(hashtextextended(:key,0))"), dict(key=key)
        )
        lease.commit()
        if not acquired:
            raise ValueError("product_recommendation_run_is_already_active")
        try:
            # Only the exclusive owner can recover orphaned runs. No wall-clock
            # timeout can steal a legitimate slow model computation.
            with engine.begin() as c:
                c.execute(
                    text(
                        "UPDATE ops.product_run SET status='failed',finished_at=now(), "
                        "failure_code='product_execution_interrupted' "
                        "WHERE product_version_id=:version AND status='running'"
                    ),
                    dict(version=binding.product_version_id),
                )
            yield str(uuid4())
        finally:
            if not lease.invalidated:
                lease.execute(
                    text("SELECT pg_advisory_unlock(hashtextextended(:key,0))"), dict(key=key)
                )


def start_revision(
    engine, binding, *, decision_session, asset_pool_revision_id, input_document, lease_owner=None
):
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("product_revision_requires_candidate")
    fingerprint = sha256_hexdigest(
        dict(
            schema="migratory_bird.product_run.v0.30",
            version=binding.product_version_id,
            decision=decision_session,
            pool=asset_pool_revision_id,
            inputs=input_document,
        )
    )
    run_id = uuid5(NAMESPACE_URL, "migratorybird:v0.30:product-run:" + fingerprint)
    args = dict(
        id=run_id,
        owner=lease_owner,
        version=binding.product_version_id,
        day=decision_session,
        fp=fingerprint,
        pool=asset_pool_revision_id,
        inputs=json.dumps(canonicalize(input_document)),
        warnings=json.dumps(list(binding.warning_codes)),
    )
    with engine.begin() as c:
        c.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            dict(key=f"product-run:{binding.product_version_id}:{decision_session}"),
        )
        prior = (
            c.execute(
                text("SELECT * FROM ops.product_run WHERE run_fingerprint=:fp FOR UPDATE"), args
            )
            .mappings()
            .one_or_none()
        )
        if prior is not None and prior["status"] == "completed":
            return prior["product_run_id"], True
        running = c.scalar(
            text(
                "SELECT product_run_id FROM ops.product_run WHERE product_version_id=:version "
                "AND decision_session=:day AND status='running' LIMIT 1"
            ),
            args,
        )
        if running is not None:
            raise ValueError("product_recommendation_run_is_already_active")
        args["base"] = c.scalar(
            text(
                "SELECT product_recommendation_id FROM product.recommendation_head "
                "WHERE product_version_id=:version"
            ),
            args,
        )
        if prior is None:
            c.execute(
                text("""INSERT INTO ops.product_run
 (product_run_id,product_version_id,decision_session,run_fingerprint,status,requested_at,started_at,
 asset_pool_revision_id,attempt_count,fencing_token,warning_codes,input_document,base_recommendation_id,lease_owner)
 VALUES(:id,:version,:day,:fp,'running',now(),now(),:pool,1,1,
 CAST(:warnings AS jsonb),CAST(:inputs AS jsonb),:base,:owner)
"""),
                args,
            )
        else:
            c.execute(
                text("""UPDATE ops.product_run SET status='running',
 requested_at=now(),started_at=now(),
 finished_at=NULL,product_recommendation_id=NULL,attempt_count=attempt_count+1,
 fencing_token=fencing_token+1,
 failure_code=NULL,failure_document=NULL,base_recommendation_id=:base,lease_owner=:owner
 WHERE product_run_id=:id
"""),
                args,
            )
    return run_id, False


def require_revision_base(connection, run_id, current_recommendation_id, *, lease_owner=None):
    row = (
        connection.execute(
            text(
                "SELECT input_document,base_recommendation_id,status,lease_owner "
                "FROM ops.product_run WHERE product_run_id=:id FOR UPDATE"
            ),
            dict(id=run_id),
        )
        .mappings()
        .one()
    )
    if lease_owner is not None and row["lease_owner"] != lease_owner:
        raise ValueError("product_execution_owner_changed")
    if row["input_document"] is None:
        return False
    if row["status"] != "running":
        raise ValueError("product_revision_not_running")
    if row["base_recommendation_id"] != current_recommendation_id:
        raise ValueError("product_revision_head_changed_retry")
    return True


def _configured_scope(engine, configuration, *, cache=None):
    from pathlib import Path
    from types import SimpleNamespace

    from style_rotation.catalog.factor_selection import FactorExperimentSelection
    from style_rotation.data.asset_pool import AssetPoolService
    from style_rotation.data.consumer_channels import canonical_selection
    from style_rotation.data.manual_selection import pool_asset_identities
    from style_rotation.data.unified import UnifiedAssetData
    from style_rotation.data.universe_identity import membership_universe
    from style_rotation.experiment.factor_session import window_projection
    from style_rotation.experiment.framework_session import FrameworkDraft

    selection = FrameworkDraft(
        selection=canonical_selection(configuration["framework_selection"])
    ).selection
    pools = AssetPoolService(engine)
    if isinstance(selection, FactorExperimentSelection):
        selection = window_projection(SimpleNamespace(pools=pools), selection)
    sources = [selection.investment, *(s for b in selection.branches for s in b.signals.sources)]
    assets = UnifiedAssetData(engine, Path("."))  # Metadata only; no file access.
    channels, securities, universes = set(), set(), set()
    cache = {} if cache is None else cache
    for source in sources:
        channels.add(source.activation_channel)
        key = ("channel", source.activation_channel)
        if key not in cache:
            pool = pools.resolve(
                profile="research_backtest", activation_channel=source.activation_channel
            )
            cache[key] = (pool, pool_asset_identities(assets, pool))
        pool, identities = cache[key]
        if source.selection.mode == "subset":
            chosen = set(source.selection.subject_keys)
            identities = tuple(i for i in identities if i.security_key in chosen)
            if {i.security_key for i in identities} != chosen:
                raise ValueError("product_dependency_identity_missing")
        else:
            universes.add(str(membership_universe(assets, pool)))
        securities.update(str(i.security_sid) for i in identities)
    # Alias price heads and identity evidence are real dependencies of canonical assets.
    with engine.connect() as c:
        links = list(
            c.execute(
                text(
                    "SELECT alias_security_sid,canonical_security_sid,effective_from,effective_to,"
                    "known_at,source_snapshot_id FROM catalog.security_identity_resolution "
                    "WHERE canonical_security_sid=ANY(CAST(:ids AS uuid[])) ORDER BY 1,3"
                ),
                dict(ids=sorted(securities)),
            )
        )
        securities.update(str(r[0]) for r in links)
        # Entitled children remain execution dependencies even outside the selected pool.
        children = c.execute(text("""WITH RECURSIVE family(sid) AS (
            SELECT unnest(CAST(:ids AS uuid[])) UNION
            SELECT r.child_security_sid FROM family f
            JOIN data.security_distribution_revision r ON r.parent_security_sid=f.sid
            JOIN data.security_distribution_head h USING(event_key,revision_id)
            WHERE r.known_at<=now() AND r.effective_session<=CURRENT_DATE
        ) SELECT sid FROM family"""), dict(ids=sorted(securities)))
        securities.update(str(r[0]) for r in children)
    from style_rotation.experiment.compatibility_dependencies import selection_dependency_roles

    return channels, securities, universes, links, selection_dependency_roles(selection)
