from dataclasses import replace

import pytest

from style_rotation.data.asset_selection import (
    AssetIdentity,
    ListingIdentity,
    ResolvedAssetSelection,
)
from style_rotation.experiment.run_context import RunContextRequest
from tests.unit.test_v025_framework_session import service as service
from tests.unit.test_v030_compile_snapshot import bundle


def inputs(service):
    draft, snapshot = bundle(service)
    window, _, _ = service._resolve_window(draft, input_snapshot=snapshot)
    evidence = snapshot.investment("investment")
    pool = snapshot.pools[0]
    identities = []
    for sid in evidence.qualification.selection.security_sids:
        state = next(s for s in pool.asset_states if s.security_sid == sid)
        identities.append(
            AssetIdentity(
                sid,
                state.security_key,
                state.name,
                state.instrument_family,
                (
                    ListingIdentity(
                        state.listing_sid,
                        state.market_key,
                        state.venue_mic,
                        state.currency,
                        state.calendar_key,
                        state.effective_from,
                        state.effective_to,
                    ),
                ),
            )
        )
    catalog = ResolvedAssetSelection(evidence.qualification.selection, tuple(identities))
    request = RunContextRequest(
        profile=pool.profile,
        activation_channel=pool.activation_channel,
        asset_pool_revision_id=pool.asset_pool_revision_id,
        asset_selection_mode="all_pool",
        selected_security_sids=(),
        factor_dataset_ids=(),
        window=window,
    )
    return request, evidence, catalog, snapshot.known_at


def test_catalog_context_reads_assets_absent_from_legacy_directory(service):
    request, evidence, catalog, known = inputs(service)
    # Old catalog has no selected assets at all. Independent facts stay intact.
    service.pools.pool = replace(service.pools.pool, asset_states=())
    context = service.contexts.resolve_qualified_unified(
        request, investment=evidence, known_at=known, catalog_selection=catalog
    )
    assert context.identity_document()["schema"].endswith("v8")
    assert set(context.available_security_sids) == set(catalog.timeline.security_sids)
    assert all(not s.is_tradable for s in context.security_asset_states)
    loaded = service.contexts.load_required_inputs(context)
    assert set(loaded.execution_market().security_sid.astype(str)) == {
        str(s) for s in context.available_security_sids
    }
    from style_rotation.experiment.unified_eligibility import eligible_investment_sessions

    assert any(eligible_investment_sessions(context.unified_investment).values())
    from style_rotation.factor.materialization import FactorMaterializationRequest

    factor = service.factors.materialize(
        loaded, FactorMaterializationRequest(("core.total_return.w5",))
    )
    assert factor.context.unified_catalog == context.unified_catalog
    # Evicting an experiment keeps shared immutable role data alive. A genuinely
    # cold role read must still reject a changed fixed binding.
    service.contexts.evict_required_inputs(context.run_context_id)
    from style_rotation.runtime.reuse_cache import ByteReuseCache

    cache = service.contexts._role_cache
    service.contexts._role_cache = ByteReuseCache(cache.maximum_bytes, cache.maximum_entries)
    binding = service.pools.pool.bindings[0]
    service.pools.pool = replace(
        service.pools.pool,
        bindings=(
            replace(binding, revision_fingerprint="e" * 64),
            *service.pools.pool.bindings[1:],
        ),
    )
    with pytest.raises(ValueError, match="changed_after_resolution:dataset_bindings"):
        service.contexts.load_required_inputs(context)


def test_catalog_context_missing_listing_does_not_invent_coordinates(service):
    request, evidence, catalog, known = inputs(service)
    catalog = replace(
        catalog, identities=(replace(catalog.identities[0], listings=()), *catalog.identities[1:])
    )
    with pytest.raises(ValueError, match="unified_asset_metadata_incomplete"):
        service.contexts.resolve_qualified_unified(
            request, investment=evidence, known_at=known, catalog_selection=catalog
        )


def test_catalog_context_rejects_different_membership_timeline(service):
    request, evidence, catalog, known = inputs(service)
    catalog = replace(catalog, timeline=replace(catalog.timeline, selection_fingerprint="f" * 64))
    with pytest.raises(ValueError, match="unified_catalog_timeline_differs"):
        service.contexts.resolve_qualified_unified(
            request, investment=evidence, known_at=known, catalog_selection=catalog
        )


def test_catalog_revision_changes_identity_and_is_checked_before_new_submit(service, monkeypatch):
    request, evidence, catalog, known = inputs(service)
    first = service.contexts.resolve_qualified_unified(
        request, investment=evidence, known_at=known, catalog_selection=catalog
    )
    changed = replace(
        catalog,
        identities=(
            replace(catalog.identities[0], name="Revised metadata"),
            *catalog.identities[1:],
        ),
    )
    second = service.contexts.resolve_qualified_unified(
        request, investment=evidence, known_at=known, catalog_selection=changed
    )
    assert first.run_context_id != second.run_context_id
    assert first.valuation_evidence_fingerprint != second.valuation_evidence_fingerprint
    monkeypatch.setattr(
        service.contexts._unified_assets, "asset_identities", lambda ids: changed.identities
    )
    with pytest.raises(ValueError, match="unified_catalog_changed_recompile"):
        service.contexts.require_current_unified_inputs(first)
    assert not service.contexts.load_required_inputs(first).execution_market().empty


def test_unknown_historical_member_remains_selected_without_price_or_trade_permission(
    service, monkeypatch
):
    from datetime import timedelta
    from uuid import UUID

    from style_rotation.data.asset_availability import AssetAvailabilityReference, read_availability
    from style_rotation.data.membership_history import MemberInterval, MembershipReference
    from style_rotation.experiment.execution_constraints import (
        build_execution_constraint_index,
        is_tradable,
    )
    from style_rotation.experiment.unified_eligibility import (
        ResolvedInvestmentEligibility,
        qualify_investment,
    )

    request, evidence, catalog, known = inputs(service)
    sid = UUID(int=1)
    q = evidence.qualification
    # An unpriced historical member still belongs in the coverage denominator.
    timeline = replace(
        q.selection,
        intervals=(
            MemberInterval(sid, q.sessions[0], q.sessions[-1] + timedelta(days=1)),
            *q.selection.intervals,
        ),
        membership_reference=MembershipReference(
            UUID(int=8),
            UUID(int=9),
            "a" * 64,
            q.sessions[0],
            q.sessions[-1],
            known,
            q.selection.intervals,
        ),
    )
    absent = read_availability(
        service.contexts._unified_assets,
        AssetAvailabilityReference(sid, None, None),
        sessions=q.sessions,
    )
    asset_inputs = tuple(
        sorted((*evidence.asset_inputs, absent), key=lambda i: str(i.reference.security_sid))
    )
    qualification = qualify_investment(
        timeline,
        tuple(i.availability for i in asset_inputs),
        sessions=q.sessions,
        factor_history_sessions=q.factor_history_sessions,
        model_readiness_sessions=q.model_readiness_sessions,
        minimum_member_coverage_ratio=0.5,
        minimum_factor_coverage_ratio=0.5,
    )
    evidence = ResolvedInvestmentEligibility(qualification, asset_inputs)
    catalog = replace(
        catalog,
        timeline=timeline,
        identities=tuple(
            sorted(
                (
                    *catalog.identities,
                    AssetIdentity(sid, "unavailable-history", "Historical member", "stock", ()),
                ),
                key=lambda i: str(i.security_sid),
            )
        ),
    )
    context = service.contexts.resolve_qualified_unified(
        request, investment=evidence, known_at=known, catalog_selection=catalog
    )
    assert sid in context.available_security_sids
    assert sid not in {i.security_sid for i in context.unified_valuation}
    assert sid not in {i.security_sid for i in context.security_asset_states}
    assert not is_tradable(build_execution_constraint_index(context), str(sid), q.sessions[-1])
    assert not service.contexts.load_required_inputs(context).execution_market().empty


def test_valuation_fingerprint_memo_keeps_exact_hash_without_retaining_context(
    service, monkeypatch
):
    import gc
    import weakref

    from style_rotation.core.canonical import sha256_hexdigest
    from style_rotation.experiment import run_context as module

    request, evidence, catalog, known = inputs(service)
    context = service.contexts.resolve_qualified_unified(
        request, investment=evidence, known_at=known, catalog_selection=catalog
    )
    from style_rotation.experiment.evidence_identity import evidence_manifest

    expected = sha256_hexdigest(
        evidence_manifest(
            context.unified_valuation, context.unified_investment, context.unified_catalog
        )
    )
    assert context.valuation_evidence_fingerprint == expected
    monkeypatch.setattr(
        module.ResolvedRunContext,
        "_valuation_evidence_fingerprint",
        lambda self: pytest.fail("immutable evidence was hashed again"),
    )
    assert context.valuation_evidence_fingerprint == expected
    reference, key = weakref.ref(context), id(context)
    del context
    gc.collect()
    assert reference() is None
    assert key not in module._VALUATION_HASHES


def test_daily_eligibility_matches_batch_including_dates_outside_evidence(service):
    from datetime import timedelta

    from style_rotation.experiment.unified_eligibility import eligible_investment_sessions

    _, evidence, _, _ = inputs(service)
    all_days = eligible_investment_sessions(evidence)
    for day in (
        evidence.qualification.sessions[0] - timedelta(days=1),
        *evidence.qualification.sessions,
        evidence.qualification.sessions[-1] + timedelta(days=1),
    ):
        actual = eligible_investment_sessions(evidence, sessions=(day,))
        assert actual == {
            sid: frozenset((day,)) if day in days else frozenset() for sid, days in all_days.items()
        }
