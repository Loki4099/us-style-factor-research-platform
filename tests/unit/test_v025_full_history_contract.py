from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from style_rotation.catalog.products import ProductRegistry
from style_rotation.product.runtime import ProductRecommendationError, ProductRecommendationService
from tests.unit.test_v025_timing_integration import CANDIDATE


def test_refrozen_candidates_keep_archived_rank_inputs_and_time_local_membership():
    registry = ProductRegistry.model_validate_json(
        (CANDIDATE / "registries/products.v0.25.0.json").read_bytes()
    )
    assert len(registry.deployment_candidates) == 8
    assert all(c.parent.asset_selection_mode == "all_pool" for c in registry.deployment_candidates)
    assert all(
        c.parent.factor_transform == "cs_rank_centered" for c in registry.deployment_candidates
    )
    research_only = [
        c.product_key
        for c in registry.deployment_candidates
        if c.deployment_grade == "RESEARCH_ONLY"
    ]
    assert research_only == ["CN_ETF_INDUSTRY_M_EW5_K3_NATR20_F0"]


@pytest.mark.parametrize("changed", [False, True])
def test_frozen_all_pool_cannot_silently_expand_at_recommendation_time(changed):
    sid = uuid4()
    extra = uuid4()
    states = [SimpleNamespace(security_sid=sid, security_key="cn:xshg:510300")]
    if changed:
        states.append(SimpleNamespace(security_sid=extra, security_key="cn:xshg:510500"))
    context = SimpleNamespace(
        security_asset_states=states,
        available_security_sids=tuple(s.security_sid for s in states),
    )
    service = object.__new__(ProductRecommendationService)
    service._run_contexts = SimpleNamespace(resolve=lambda request: context)
    plan = SimpleNamespace(run_context_request=object())
    config = {
        "rotation_parent": {
            "asset_selection_mode": "all_pool",
            "security_allowlist": ["cn:xshg:510300"],
        }
    }
    if changed:
        with pytest.raises(ProductRecommendationError, match="rotation_parent_frozen_pool_changed"):
            service._validate_rotation_allowlist(plan, config)
    else:
        service._validate_rotation_allowlist(plan, config)
