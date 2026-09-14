"""Read all eight Product pages and exercise the research-only activation guard."""

import json

from fastapi.testclient import TestClient
from v025_candidate_runtime import ROOT, compose


def main():
    app, _, _, promoted = compose()
    report = {"release_sha256": promoted["release_sha256"], "products": {}}
    with TestClient(app) as client:
        response = client.get("/api/v2/current/products")
        response.raise_for_status()
        catalog = response.json()
        assert catalog["context"]["system_version"] == "0.25.0"
        assert len(catalog["items"]) == 11
        assert (
            len(
                [
                    p
                    for p in catalog["items"]
                    if p["production_activation_channel"].startswith("production_us_")
                ]
            )
            == 3
        )
        by_key = {p["product_key"]: p for p in catalog["items"]}
        for candidate, product in promoted["products"].items():
            key = product["product_key"]
            summary = by_key[key]
            response = client.get("/api/v2/current/products/" + key)
            response.raise_for_status()
            detail = response.json()
            assert len(detail["backtests"]) == 2
            if product["candidate_active"]:
                assert summary["recommendation_state"] == "current"
                assert summary["recommendation_decision_session"] is not None
            else:
                rejected = client.post(
                    "/api/v2/current/products/" + key + "/activate",
                    json={
                        "product_version_id": product["product_version_id"],
                        "expected_generation": 0,
                    },
                )
                assert rejected.status_code >= 400
                assert "product_research_only_cannot_activate" in rejected.text
                again = client.get("/api/v2/current/products/" + key).json()
                assert again["summary"]["lifecycle_state"] == "not_activated"
                report["research_only_activation_rejected"] = True
            report["products"][candidate] = {
                "lifecycle": summary["lifecycle_state"],
                "recommendation": summary["recommendation_state"],
                "backtest_cost_profiles": [b["cost_profile_key"] for b in detail["backtests"]],
            }
    report["status"] = "eight_product_api_accepted"
    (ROOT / "reports/v0.25/deployment-api.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    print(report["status"], flush=True)


if __name__ == "__main__":
    main()
