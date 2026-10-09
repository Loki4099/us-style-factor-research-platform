"""Observe the normal client's worker; never acquire, publish or start another worker."""

import argparse
import json
import time
from datetime import UTC, datetime
import os
from pathlib import Path

import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=int, default=2400)
    args = parser.parse_args()
    path = Path(os.environ.get("MIGRATORYBIRD_VALIDATION_DIR", "reports/v0.30/p1/fifth5")) / "client-automatic-update.json"
    started, previous = time.monotonic(), None
    observations = json.loads(path.read_bytes()).get("observations", []) if path.exists() else []
    with httpx.Client(timeout=45) as client:
        while time.monotonic() - started < args.timeout:
            try:
                response = client.get("http://127.0.0.1:8000/api/v2/data-freshness")
                response.raise_for_status()
                data = response.json()
            except httpx.HTTPError as error:
                print(
                    json.dumps(
                        dict(
                            event="client_temporarily_unavailable", error_type=type(error).__name__
                        )
                    ),
                    flush=True,
                )
                time.sleep(5)
                continue
            targets = {r["market"]: r["expected_session"] for r in data["lanes"]}
            rolling = {r["product_key"]: r for r in data["rolling_backtests"]}
            summary = dict(
                input_architecture=data.get("input_architecture"),
                worker_alive=data["worker_alive"],
                lanes={
                    r["lane"]: [r["production_through"], r["research_through"]]
                    for r in data["lanes"]
                },
                recommendations_current=sum(r["recommendation_current"] for r in data["products"]),
                backtests_current=sum(
                    rolling.get(r["product_key"], {}).get("coverage_end", "")
                    >= targets[r["market"]]
                    and rolling.get(r["product_key"], {}).get("inputs_current", False)
                    for r in data["products"]
                ),
                products=len(data["products"]),
            )
            passed = (
                summary["input_architecture"] == "unified_asset_dimensions"
                and summary["worker_alive"]
                and bool(data["products"])
                and all(r["production_current"] and r["research_current"] for r in data["lanes"])
                and summary["recommendations_current"] == summary["products"]
                and summary["backtests_current"] == summary["products"]
            )
            if summary != previous:
                observations.append(dict(at=datetime.now(UTC).isoformat(), **summary))
                print(json.dumps(observations[-1]), flush=True)
                previous = summary
            path.write_text(
                json.dumps(
                    dict(
                        passed=passed,
                        observations=observations,
                        latest=data,
                        observer_only=True,
                        full_acceptance=False,
                    ),
                    indent=2,
                )
                + "\n"
            )
            if passed:
                return
            time.sleep(30)
    raise RuntimeError("client_automatic_updates_not_yet_complete_see_report")


if __name__ == "__main__":
    main()
