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
