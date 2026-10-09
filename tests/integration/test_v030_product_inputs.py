"""Read-only candidate product input admission; never publishes recommendations."""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.asset_selection import ResolvedAssetSelection
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.experiment.framework_inputs import FrameworkInputResolver
from style_rotation.experiment.framework_session import FrameworkDraft
from style_rotation.experiment.run_context import RunContextRequest, RunContextService
from style_rotation.experiment.unified_inputs import resolve_unified_framework_inputs
from tests.unit.test_v025_framework_inputs import draft as sample_draft

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "channel",
    [
        "production_us_etf_exact20",
        "production_cn_etf_style9_plus_star1",
        "production_cn_etf_industry6",
    ],
)
def test_candidate_product_admission_reads_fixed_unified_evidence(channel):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    cfg = json.loads(Path("deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"])
    assert engine.url.database == "style_rotation_v030_candidate"
    try:
        root = Path(cfg["output_root"]) / "asset-data"
        pools = AssetPoolService(engine)
        assets = UnifiedAssetData(engine, root)
        contexts = RunContextService(
            pools, project_root=Path.cwd(), data_root=root, unified_assets=assets
        )
        pool = pools.resolve(profile="production_current", activation_channel=channel)
        sid = sorted(pool.available_security_sids, key=str)[0]
        key = next(s.security_key for s in pool.asset_states if s.security_sid == sid)
        doc = sample_draft()
        subjects = {"mode": "subset", "subject_keys": [key]}
        doc["investment"] = dict(activation_channel=channel, selection=subjects)
        doc["branches"][0]["signals"]["sources"][0].update(
            activation_channel=channel, selection=subjects
        )
        service = SimpleNamespace(
            pools=pools,
            contexts=contexts,
            data_root=root,
            resolver=FrameworkInputResolver(pools, contexts),
        )
        inputs = resolve_unified_framework_inputs(
            service, FrameworkDraft(selection=doc), profile="production_current"
        )
        assert inputs.context.unified_investment is not None
        assert all(c.profile == "production_current" for c in inputs.contexts)
        inputs.require_current(service)
        frame = contexts.load_required_inputs(inputs.context).execution_market()
        assert frame.session_date.max().date() == inputs.window.result_end_session
        assert inputs.window.result_end_session <= pool.coverage_end
        assert inputs.document()["source_contexts"]
        assert inputs.context.identity_document()["schema"].endswith("v8")
        assert inputs.context.identity_document()["dependency_policy"] == "actual_roles.v1"
        assert inputs.context.unified_catalog
        assert all(c.unified_catalog for c in inputs.contexts)
        investment = inputs.context.unified_investment
        catalog = ResolvedAssetSelection(
            investment.qualification.selection,
            assets.asset_identities(inputs.context.available_security_sids),
        )
        request = RunContextRequest(
            profile=pool.profile,
            activation_channel=channel,
            asset_pool_revision_id=pool.asset_pool_revision_id,
            asset_selection_mode="subset",
            selected_security_sids=(sid,),
            factor_dataset_ids=(),
            window=inputs.window,
        )
        independent = contexts.resolve_qualified_unified(
            request,
            investment=investment,
            known_at=inputs.snapshot.known_at,
            catalog_selection=catalog,
        )
        assert independent.identity_document()["schema"].endswith("v8")
        contexts.require_current_unified_inputs(independent)
        assert contexts.load_required_inputs(independent).execution_market().equals(frame)
    finally:
        engine.dispose()


def test_candidate_application_wires_experiment_and_product_together(monkeypatch):
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("candidate disabled")
    from fastapi.testclient import TestClient

    from style_rotation.api import app as module
    from style_rotation.product import runtime
    from style_rotation.runtime.application import compose_candidate

    captured = {}
    original_runtime = module._production_runtime
    original_product = runtime.ProductRecommendationService

    def production(*args, **kwargs):
        captured["runtime"] = original_runtime(*args, **kwargs)
        return captured["runtime"]

    def products(*args, **kwargs):
        captured["products"] = original_product(*args, **kwargs)
        return captured["products"]

    monkeypatch.setattr(module, "_production_runtime", production)
    monkeypatch.setattr(runtime, "ProductRecommendationService", products)
    app = compose_candidate(acquire_runtime_lease=False, auto_update=False, unified_inputs=True)
    with TestClient(app):
        assert captured["runtime"].framework_sessions.unified_inputs
        assert captured["runtime"].run_contexts._unified_assets is not None
        assert captured["products"]._unified_framework_inputs
        assert captured["products"]._framework_sessions is captured["runtime"].framework_sessions
