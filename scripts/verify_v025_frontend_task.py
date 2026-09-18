"""Archive and independently check an experiment already submitted through the UI (GET only)."""

import argparse
import hashlib
import json
import math
import zipfile
from datetime import datetime
from pathlib import Path
from uuid import UUID

import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("task", type=UUID)
    parser.add_argument("--expected-paths", type=int, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = root / "reports/v0.25"
    archive = output / f"formal-regression-{args.task}.zip"
    report = {"task_id": str(args.task), "paths": [], "read_only_check": True}
    base_signatures = {}
    with httpx.Client(base_url="http://127.0.0.1:8000", timeout=120) as client:
        prefix = f"/api/v2/current/framework/tasks/{args.task}"

        def get(suffix):
            response = client.get(prefix + suffix)
            response.raise_for_status()
            return response.json()

        task, detail, result = get(""), get("/detail"), get("/result")
        assert task["status"] == "completed", task
        assert len(result["paths"]) == args.expected_paths
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            for name, value in (("task", task), ("configuration", detail), ("result", result)):
                bundle.writestr(name + ".json", json.dumps(value, ensure_ascii=False))
            for path in result["paths"]:
                evidence = get(f"/result/{path['result_id']}")
                bundle.writestr(path["result_id"] + ".json", json.dumps(evidence))
                daily = evidence["daily_path"]
                first, last = daily[0], daily[-1]
                days = (
                    datetime.fromisoformat(last["session_date"])
                    - datetime.fromisoformat(first["session_date"])
                ).days
                cagr = (last["net_nav"] / first["net_nav"]) ** (365.2425 / days) - 1
                assert math.isclose(cagr, path["cagr"], abs_tol=1e-8)
                assert len(daily) == path["sessions"]
                returns = [
                    b["net_nav"] / a["net_nav"] - 1 for a, b in zip(daily, daily[1:], strict=False)
                ]
                assert all(math.isfinite(x) for x in returns)
                for target in evidence["targets"]:
                    weights = [float(x) for x in target["asset_weights"].values()]
                    assert all(w >= 0 for w in weights)
                    assert abs(sum(weights) + float(target["cash_weight"]) - 1) < 1e-8
                    assert target["execution_session"] > target["decision_session"]
                trace = [
                    (r["session_date"], r["base_asset_weights"])
                    for r in evidence["timing_trace"]
                    if r["base_asset_weights"]
                ]
                if path["cross_frequency"] and path["timing_frequency"]:
                    signature = hashlib.sha256(
                        json.dumps(trace, sort_keys=True).encode()
                    ).hexdigest()
                    previous = base_signatures.setdefault(path["cross_frequency"], signature)
                    assert previous == signature, "timing_or_cost_changed_cross_sectional_selection"
                report["paths"].append(
                    {**path, "checked_cagr": cagr, "budget_and_next_session_execution": "passed"}
                )
    report.update(
        status="passed",
        archive=archive.name,
        archive_sha256=hashlib.sha256(archive.read_bytes()).hexdigest(),
        cross_selection_signatures=base_signatures,
    )
    target = output / f"formal-regression-{args.task}.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "status": "passed",
                "paths": len(report["paths"]),
                "archive_bytes": archive.stat().st_size,
            }
        )
    )


if __name__ == "__main__":
    main()
