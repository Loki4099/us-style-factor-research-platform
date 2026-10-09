"""Verify normal service stop/restart and unchanged-input idempotence after updates finish."""

import json
import os
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx
from sqlalchemy import create_engine, text

from style_rotation.runtime.pipeline_worker import LOCK_ID

ROOT = Path(__file__).resolve().parents[1]


def main():
    cfg = json.loads((ROOT / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    assert engine.url.database == "style_rotation_v030_candidate"
    report = {"full_acceptance": False}

    def snapshot():
        with engine.connect() as c:
            return {
                "asset_heads": [
                    tuple(map(str, r))
                    for r in c.execute(
                        text(
                            "SELECT usage_profile,activation_channel,asset_pool_revision_id "
                            "FROM data.asset_pool_head ORDER BY 1,2"
                        )
                    )
                ],
                "recommendation_heads": [
                    tuple(map(str, r))
                    for r in c.execute(
                        text(
                            "SELECT product_version_id,product_recommendation_id,generation "
                            "FROM product.recommendation_head ORDER BY 1"
                        )
                    )
                ],
                "releases": c.scalar(text("SELECT count(*) FROM data.asset_pool_release")),
                "rolling_backtests": c.scalar(
                    text("SELECT count(*) FROM product.rolling_backtest")
                ),
                "product_runs": c.scalar(text("SELECT count(*) FROM ops.product_run")),
            }

    def worker_pid():
        with engine.connect() as c:
            return c.scalar(
                text(
                    "SELECT process_id FROM ops.pipeline_worker "
                    "WHERE worker_key='v030-independent-worker'"
                )
            )

    def lock_is_available():
        with engine.connect() as c:
            acquired = c.scalar(text("SELECT pg_try_advisory_lock(:id)"), {"id": LOCK_ID})
            if acquired:
                c.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": LOCK_ID})
            return acquired

    def service(name):
        args = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / f"{name}-services.ps1"),
        ]
        if name == "start":
            args += ["-SkipFrontendBuild"]
        environment = dict(os.environ)
        if os.name == "nt":
            # A Python child of PowerShell 7 inherits its module search path;
            # Windows PowerShell 5 needs its own built-in modules first.
            native_modules = str(
                Path(environment["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/Modules"
            )
            environment["PSMODULEPATH"] = (
                native_modules + os.pathsep + environment.get("PSMODULEPATH", "")
            )
        result = subprocess.run(
            args,
            env=environment,
            cwd=ROOT,
            capture_output=True,
            timeout=180,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if result.returncode:
            raise RuntimeError(f"{name}_services_failed")

    with httpx.Client(timeout=60) as client:
        response = client.get("http://127.0.0.1:8000/api/v2/data-freshness")
        response.raise_for_status()
        data = response.json()
        targets = {r["market"]: r["expected_session"] for r in data["lanes"]}
        rolling = {r["product_key"]: r for r in data["rolling_backtests"]}
        assert data.get("input_architecture") == "unified_asset_dimensions"
        assert data["worker_alive"] and not data["tasks"], "updates_still_running"
        assert all(r["production_current"] and r["research_current"] for r in data["lanes"])
        assert data["products"] and all(r["recommendation_current"] for r in data["products"])
        assert all(
            rolling.get(r["product_key"], {}).get("coverage_end", "") >= targets[r["market"]]
            and rolling.get(r["product_key"], {}).get("inputs_current", False)
            for r in data["products"]
        )
        report["before"] = snapshot()
        first_pid = worker_pid()
        assert not lock_is_available(), "worker_lock_missing"
        service("start")
        report["repeat_start_reused_worker"] = worker_pid() == first_pid
        assert report["repeat_start_reused_worker"]
        service("stop")
        try:
            deadline = time.monotonic() + 15
            while not lock_is_available() and time.monotonic() < deadline:
                time.sleep(1)
            report["stop_released_worker_lock"] = lock_is_available()
        finally:
            restarted = datetime.now(UTC)
            service("start")
        assert report["stop_released_worker_lock"]
        deadline = time.monotonic() + 120
        while True:
            response = client.get("http://127.0.0.1:8000/api/v2/data-freshness")
            response.raise_for_status()
            after = response.json()
            beat = datetime.fromisoformat(after["worker_heartbeat"])
            if after["worker_alive"] and beat >= restarted:
                break
            assert time.monotonic() < deadline, "restarted_worker_not_observed"
            time.sleep(5)
        report["new_worker_pid"] = worker_pid()
        assert report["new_worker_pid"] != first_pid and not lock_is_available()
        print(
            "Normal restart verified; observing another 90 seconds for duplicate publication.",
            flush=True,
        )
        for _ in range(3):
            time.sleep(30)
        report["after"] = snapshot()
        report["unchanged_input_idempotent"] = report["before"] == report["after"]
        response = client.get("http://127.0.0.1:8000/api/v2/data-freshness")
        response.raise_for_status()
        final = response.json()
        report["worker_stayed_alive"] = (
            final["worker_alive"]
            and worker_pid() == report["new_worker_pid"]
            and not lock_is_available()
            and not final["tasks"]
        )
        report["passed"] = report["unchanged_input_idempotent"] and report["worker_stayed_alive"]
        report["at"] = datetime.now(UTC).isoformat()
        path = ROOT / "reports/v0.30/p1/round3-acceptance/client-lifecycle.json"
        path.write_text(json.dumps(report, indent=2) + "\n")
        assert report["passed"], "unchanged_inputs_created_new_publications"
        print(
            json.dumps({k: v for k, v in report.items() if k not in {"before", "after"}}),
            flush=True,
        )
    engine.dispose()


if __name__ == "__main__":
    main()
