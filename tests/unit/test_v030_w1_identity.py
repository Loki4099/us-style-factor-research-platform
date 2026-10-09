import gc
import weakref
from dataclasses import dataclass, replace
from datetime import timedelta
from uuid import uuid4

import pytest

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.compatibility_dependencies import compatibility_dependencies
from style_rotation.experiment.evidence_identity import compact_identity, evidence_digest
from tests.unit import test_v025_framework_session as fixtures
from tests.unit.test_v030_catalog_context import inputs

service = fixtures.service


def context_for(service):
    request, evidence, catalog, known = inputs(service)
    return service.contexts.resolve_qualified_unified(
        request, investment=evidence, known_at=known, catalog_selection=catalog
    )


def test_legacy_v6_export_and_factor_binding_remain_compatible(service, monkeypatch):
    context = context_for(service)
    legacy_doc = context._legacy_identity_document()
    legacy = replace(
        context, compact_evidence_identity=False, run_context_id=sha256_hexdigest(legacy_doc)
    )
    assert legacy.identity_document() == legacy_doc
    assert legacy_doc["schema"].endswith("v6")
    assert legacy.valuation_evidence_fingerprint == sha256_hexdigest(
        (legacy.unified_valuation, legacy.unified_investment, legacy.unified_catalog)
    )
    assert context.evidence_document()["unified_investment"] == legacy_doc["unified_investment"]
    # New factor binding must never expand the evidence tree with asdict.
    import style_rotation.experiment.run_context as module

    monkeypatch.setattr(module, "asdict", lambda _: pytest.fail("expanded evidence"))
    rebound = context.bind_factor_dataset_ids((uuid4(),))
    assert rebound.unified_investment is context.unified_investment
    assert rebound.run_context_id != context.run_context_id


def test_dependency_changes_and_request_clock(service):
    c = context_for(service)
    base = c._base_identity_document()
    identity = c.identity_document()

    def make(b=base, price=c.unified_valuation, inv=c.unified_investment, cat=c.unified_catalog):
        return compact_identity(b, price, inv, cat)

    assert make({**base, "asset_pool_revision_id": uuid4(), "quality_gate_id": uuid4()}) == identity
    assert (
        make({**base, "knowledge_cutoff_at": c.knowledge_cutoff_at + timedelta(seconds=1)})
        != identity
    )
    clocks = tuple(
        replace(r, knowledge_cutoff=r.knowledge_cutoff + timedelta(seconds=1))
        for r in c.unified_valuation
    )
    assert make(price=clocks) != identity  # normalized source cutoff is part of evidence
    first = c.unified_valuation[0]
    price = replace(
        first, parts=(replace(first.parts[0], dataset_revision_id=uuid4()), *first.parts[1:])
    )
    assert make(price=(price, *c.unified_valuation[1:])) != identity
    bindings = tuple(
        {**b, "revision_fingerprint": "b" * 64} if b["dataset_role"] == "calendar" else b
        for b in base["dataset_bindings"]
    )
    assert make({**base, "dataset_bindings": bindings}) != identity
    assert make({**base, "resolved_window": {"changed": True}}) != identity
    assert (
        make(cat=(replace(c.unified_catalog[0], name="renamed"), *c.unified_catalog[1:]))
        != identity
    )
    assert evidence_digest(first) != evidence_digest(clocks[0])  # audit retains the request clock


def test_pool_role_mapping_preserves_reference_data(service):
    pool = service.pools.pool
    before = compatibility_dependencies(pool)
    updated = replace(
        pool,
        asset_pool_revision_id=uuid4(),
        quality_gate_id=uuid4(),
        bindings=tuple(
            replace(b, dataset_revision_id=uuid4()) if b.dataset_role == "valuation_market" else b
            for b in pool.bindings
        ),
    )
    assert compatibility_dependencies(updated) == before
    for binding in pool.bindings:
        if binding.dataset_role == "valuation_market":
            continue
        changed = replace(
            pool,
            bindings=tuple(
                replace(b, dataset_revision_id=uuid4()) if b is binding else b
                for b in pool.bindings
            ),
        )
        assert compatibility_dependencies(changed) != before


def test_immutable_cache_does_not_retain_records():
    @dataclass(frozen=True)
    class Record:
        data: tuple

    record = Record((1, "one"))
    digest = evidence_digest(record)
    assert digest == evidence_digest(Record((1, "one")))
    assert digest != evidence_digest(Record((2, "one")))
    ref = weakref.ref(record)
    del record
    gc.collect()
    assert ref() is None
    with pytest.raises(TypeError, match="immutable"):
        evidence_digest(Record(([1],)))


def test_same_facts_new_compatibility_publication_rebinds_cached_audit(service):
    c = context_for(service)
    loaded = service.contexts.load_required_inputs(c)
    updated = replace(c, asset_pool_revision_id=uuid4(), quality_gate_id=uuid4())
    again = service.contexts.load_required_inputs(updated)
    assert again.context is updated
    assert loaded.context is c
    assert again.execution_market().equals(loaded.execution_market())


def test_later_request_time_pins_same_source_identity(service):
    request, evidence, catalog, known = inputs(service)
    a = service.contexts.resolve_qualified_unified(
        request, investment=evidence, known_at=known, catalog_selection=catalog
    )
    b = service.contexts.resolve_qualified_unified(
        request,
        investment=evidence,
        known_at=known + timedelta(seconds=10),
        catalog_selection=catalog,
    )
    assert a.run_context_id == b.run_context_id


def test_publication_fence_ignores_only_replaced_pool_metadata(service):
    from types import SimpleNamespace

    from style_rotation.experiment.unified_inputs import UnifiedFrameworkInputs

    c = context_for(service)
    pool = service.pools.pool
    inputs = SimpleNamespace(snapshot=SimpleNamespace(pools=(pool,)), contexts=(c,))
    service.pools.pool = replace(pool, asset_pool_revision_id=uuid4())
    from unittest.mock import Mock

    gate = Mock()
    boundary = SimpleNamespace(pools=service.pools, contexts=gate)
    UnifiedFrameworkInputs.require_current(inputs, boundary)
    gate.require_current_unified_inputs.assert_called_once_with(c)
    service.pools.pool = replace(
        service.pools.pool,
        bindings=tuple(
            replace(b, dataset_revision_id=uuid4()) if b.dataset_role == "calendar" else b
            for b in pool.bindings
        ),
    )
    with pytest.raises(ValueError, match="inputs_changed"):
        UnifiedFrameworkInputs.require_current(inputs, boundary)
