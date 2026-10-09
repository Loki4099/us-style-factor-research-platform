from dataclasses import replace
from datetime import timedelta

import pytest

from style_rotation.experiment.framework_inputs import FrameworkInputSnapshot
from tests.unit.test_v025_framework_session import service as service
from tests.unit.test_v030_compile_snapshot import bundle


def context(service, draft, snapshot, window):
    fixed = FrameworkInputSnapshot(
        snapshot.pools, (("investment", snapshot.investment("investment")),), snapshot.known_at
    )
    return service.resolver.resolve_investment(
        draft.selection.investment, window=window, snapshot=fixed
    )


def test_fixed_context_consumes_evidence_without_price_or_status_heads(service, monkeypatch):
    draft, snapshot = bundle(service)
    window, _, _ = service._resolve_window(draft, input_snapshot=snapshot)
    before = context(service, draft, snapshot, window)
    assets = service.contexts._unified_assets

    def forbidden(*args, **kwargs):
        pytest.fail("fixed input was replaced by a mutable head lookup")

    monkeypatch.setattr(assets, "security_reference", forbidden)
    monkeypatch.setattr(assets, "status_reference", forbidden)
    after = context(service, draft, snapshot, window)
    assert after.run_context_id == before.run_context_id
    assert after.unified_valuation == before.unified_valuation
    assert not service.contexts.load_required_inputs(after).execution_market().empty


def test_current_input_check_still_detects_new_price_revision(service, monkeypatch):
    draft, snapshot = bundle(service)
    window, _, _ = service._resolve_window(draft, input_snapshot=snapshot)
    fixed = context(service, draft, snapshot, window)
    assets = service.contexts._unified_assets
    original = assets.security_reference

    def changed(*args, **kwargs):
        ref = original(*args, **kwargs)
        return replace(
            ref, parts=tuple(replace(p, revision_fingerprint="f" * 64) for p in ref.parts)
        )

    monkeypatch.setattr(assets, "security_reference", changed)
    assert context(service, draft, snapshot, window).run_context_id == fixed.run_context_id
    with pytest.raises(ValueError, match="unified_inputs_changed_recompile"):
        service.contexts.require_current_unified_inputs(fixed)


@pytest.mark.parametrize("kind", ["missing_price", "future_price"])
def test_fixed_context_rejects_invalid_evidence_before_replay(service, kind):
    draft, snapshot = bundle(service)
    window, _, _ = service._resolve_window(draft, input_snapshot=snapshot)
    investment = snapshot.investment("investment")
    first = investment.asset_inputs[0]
    price = (
        None
        if kind == "missing_price"
        else replace(first.reference.price, knowledge_cutoff=snapshot.known_at + timedelta(days=1))
    )
    first = replace(first, reference=replace(first.reference, price=price))
    changed = replace(investment, asset_inputs=(first, *investment.asset_inputs[1:]))
    fixed = replace(snapshot, unified_inputs=(("investment", changed),))
    expected = (
        "unified_investment_price_missing"
        if kind == "missing_price"
        else "newer_than_knowledge_cutoff"
    )
    with pytest.raises(ValueError, match=expected):
        context(service, draft, fixed, window)
