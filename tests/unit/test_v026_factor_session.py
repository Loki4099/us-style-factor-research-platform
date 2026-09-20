import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.experiment.framework_session import FrameworkDraft, FrameworkSessionService
from style_rotation.signal.materialization import SignalMaterializationService
from tests.unit.test_v024_wp6_api_contract import _Reader
from tests.unit.test_v026_factor_data import ROOT, system
from tests.unit.test_v026_factor_execution import selection


def verify_session(path):
    with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(max_workers=1) as lane:
        setup = system.__wrapped__(patch, path)
        data, boundary, frames, _, sessions, _ = setup
        for role in ("valuation_market", "benchmark_market"):
            frames[role]["open_adj"] = frames[role].close_adj
        load = boundary.load_dataset

        def load_optional(pool, **kwargs):
            kwargs["start"] = kwargs.get("start") or pool.coverage_start
            kwargs["end"] = kwargs.get("end") or pool.coverage_end
            return load(pool, **kwargs)

        patch.setattr(boundary, "load_dataset", load_optional)
        service = FrameworkSessionService(
            boundary,
            data._contexts,
            data._factors,
            SignalMaterializationService(cache_root=path / "signals"),
            data_root=path,
            execution_lane=lane,
        )
        draft = FrameworkDraft(
            selection=selection(setup), start=sessions[1265].date(), end=sessions[-1].date()
        )
        with TestClient(create_app(_Reader(), framework_sessions=service)) as client:
            capabilities = client.get("/api/v2/current/factor-catalog/capabilities").json()
            assert capabilities["enabled"] is True
            assert len(capabilities["catalog"]["entries"]) == 223
            for query in ("RSP/SPY", "相对对数收益", "relative log return"):
                response = client.get("/api/v2/current/factor-catalog", params={"search": query})
                assert response.status_code == 200
                assert "context.RSP_SPY_REL_LOGRET_63" in {
                    e["factor_id"] for e in response.json()["items"]
                }
            assert (
                client.get("/api/v2/current/factor-catalog", params={"search": "YC_10Y"}).json()[
                    "total_count"
                ]
                == 0
            )
            profile = client.get(
                "/api/v2/current/factor-catalog/market.spy.realized_volatility.w60"
            )
            assert profile.status_code == 200
            assert profile.json()["catalog"]["entry"]["inputs"][0]["subject_key"] == "v024:spy"
            response = client.post(
                "/api/v2/current/framework/window", json=draft.model_dump(mode="json")
            )
            assert response.status_code == 200, response.text
            original_pool = boundary.pools[setup[3].activation_channel]
            boundary.pools[original_pool.activation_channel] = replace(
                original_pool,
                bindings=tuple(
                    b for b in original_pool.bindings if b.dataset_role != "equal_weight_benchmark"
                ),
            )
            missing = client.post(
                "/api/v2/current/framework/window", json=draft.model_dump(mode="json")
            )
            assert missing.status_code == 422
            assert "equal_weight_benchmark" in missing.text
            boundary.pools[original_pool.activation_channel] = original_pool
            compiled = client.post(
                "/api/v2/current/framework/compilations", json=draft.model_dump(mode="json")
            )
            assert compiled.status_code == 201, compiled.text
            doc = compiled.json()
            assert doc["selection"]["schema_version"] == "v0.26.framework_experiment.v1"
            assert all("sources" not in b["signals"] for b in doc["selection"]["branches"])
            task = client.post(
                "/api/v2/current/framework/tasks",
                json={"compiled_id": doc["compiled_id"], "submission_key": str(uuid4())},
            )
            assert task.status_code == 202, task.text
            lane.submit(lambda: None).result(timeout=45)
            task_id = task.json()["task_id"]
            status = client.get(f"/api/v2/current/framework/tasks/{task_id}").json()
            assert status["status"] == "completed", (status, list(service.results.values()))
            result = client.get(f"/api/v2/current/framework/tasks/{task_id}/result")
            assert result.status_code == 200, result.text
            assert len(result.json()["paths"]) == 2
            verify_product(service, boundary, client, task_id, path, patch)


def verify_product(service, boundary, client, task_id, path, patch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import UUID

    import style_rotation.product.framework_promotion as promotion_module
    from style_rotation.data.production import PRODUCTION_LANES
    from style_rotation.product.framework_promotion import (
        FrameworkPromotionRequest,
        promote_framework,
    )
    from style_rotation.product.framework_recommendation import run_framework_due
    from style_rotation.product.promotion import ProductPromotionService
    from style_rotation.product.runtime import _ProductBinding

    lanes = dict(PRODUCTION_LANES)
    for channel in boundary.pools:
        lanes[channel] = replace(
            PRODUCTION_LANES["us_etf_exact20"],
            research_source_channel=channel,
            activation_channel=channel.replace("research_", "production_"),
        )
    patch.setattr(promotion_module, "PRODUCTION_LANES", lanes)
    patch.setattr(
        promotion_module, "_research_quality_document", lambda *a, **kw: {"warning_codes": []}
    )
    promotion = ProductPromotionService(
        SimpleNamespace(connect=lambda: nullcontext(None)), product_root=path / "products"
    )
    patch.setattr(promotion, "_persist", lambda prepared, definition: prepared)
    status = client.get(f"/api/v2/current/framework/tasks/{task_id}").json()
    assert status["product_promotion_allowed"] is True
    result = service.result(UUID(task_id), actor="local")
    promoted = promote_framework(
        promotion,
        service,
        UUID(task_id),
        FrameworkPromotionRequest(
            definition={"product_key": "owned_fixture", "display_name": "Owned fixture"},
            source_result_id=result.paths[0].result_id,
            user_confirmation=True,
        ),
        actor="local",
    )
    config = promoted.version.resolved_configuration
    assert config["schema"].endswith("v0.26")
    assert config["input_contexts"]
    assert len(promoted.evidence.partitions) == 2
    assert "sources" not in config["framework_selection"]["branches"][0]["signals"]
    boundary.pools = {
        c.replace("research_", "production_"): replace(
            p,
            activation_channel=c.replace("research_", "production_"),
            profile="production_current",
        )
        for c, p in boundary.pools.items()
    }
    runner = SimpleNamespace(
        _framework_sessions=service,
        _production_refresh=None,
        _start_run=Mock(return_value=(uuid4(), False)),
        _persist_recommendation=Mock(return_value=uuid4()),
        _fail_run=Mock(),
    )
    binding = _ProductBinding("owned_fixture", uuid4(), "a" * 64, config, ())
    published = run_framework_due(runner, binding)
    assert published.status == "completed", runner._fail_run.call_args
    recommendation = runner._persist_recommendation.call_args.kwargs["recommendation"]
    assert recommendation.data_known_at <= recommendation.decision_cutoff_at
    assert abs(sum(m.target_weight for m in recommendation.members) - 1) < 1e-10


def test_isolated_candidate_catalog_compile_submit_and_read_results(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from pathlib import Path; import sys; "
            "from tests.unit.test_v026_factor_session import verify_session; "
            "verify_session(Path(sys.argv[1]))",
            str(tmp_path),
        ],
        cwd=ROOT,
        env={
            **os.environ,
            "STYLE_ROTATION_CANDIDATE_MANIFEST": str(
                ROOT / "v0.26/contracts/contract_release.v0.26.0.json"
            ),
        },
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
