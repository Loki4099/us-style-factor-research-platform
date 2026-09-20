"""Read-only acceptance audit of products actually deployed through the UI."""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-partial", action="store_true")
    parser.add_argument("--port", type=int, choices=(8000, 8026), default=8026)
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}/api/v2/current/products"

    def read(url):
        with urlopen(url, timeout=60) as response:  # noqa: S310
            return json.load(response)

    catalog = {p["product_key"]: p for p in read(base)["items"]}
    plan = json.loads((ROOT / "v0.26/inventory/s6-deployment-plan.json").read_bytes())
    results = []
    for expected in plan["items"]:
        key = expected["product_key"]
        summary = catalog.get(key)
        if summary is None or summary["lifecycle_state"] != "active":
            results.append({"product_key": key, "status": "not_deployed"})
            continue
        detail = read(base + "/" + key + "?max_points=2")
        configuration = detail["method"]["strategy"]["framework_configuration"]["selection"]
        if configuration["schema_version"] != "v0.26.framework_experiment.v1":
            results.append({"product_key": key, "status": "old_contract"})
            continue
        branches = {b["framework"]: b for b in configuration["branches"]}
        cross = branches["cross_sectional"]
        factors = cross["signals"]["factors"]
        assert [f["factor_id"] for f in factors] == expected["factor_ids"], key
        assert cross["frequencies"] == [expected["frequency"]], key
        assert cross["top_k"] == expected["top_k"], key
        assert cross["holding_buffer_rank"] == expected["holding_buffer_rank"], key
        ranked = expected["market"] == "CN" or key in {
            "sp500_mom12_7_raw_defense",
            "sp500_realvol60_resi30_static_defense",
        }
        assert all(
            f["transforms"] == ([{"transform": "cs_rank", "direction": 1}] if ranked else [])
            for f in factors
        ), key
        model = cross["signals"]["model"]
        if expected["market"] == "CN":
            for field in ("family_key", "training_preset_key", "target_key"):
                assert model[field] == expected["model"][field], (key, field)
        else:
            families = {
                "M0_FIXED_RAW": "single_signal_identity",
                "M1_LINEAR": "ridge_cross_sectional_regression",
                "M2_SHALLOW_LGBM": "lightgbm_cross_sectional_regression",
                "M2_SHALLOW_LGBM_100": "lightgbm_cross_sectional_regression",
            }
            family = (
                "flat_equal_weight_mean"
                if "static_defense" in key
                else families[expected["original_model"]]
            )
            assert model["family_key"] == family, key
            if expected["original_model"] != "M0_FIXED_RAW":
                targets = {
                    "Y_RET_RANK_H5": "forward_rank_h5",
                    "Y_RET_RANK_H10": "forward_rank_h10",
                    "Y_RET_RANK_H21": "forward_rank_h21",
                    "Y_TOP20_NATIVE": "forward_top20pct_h5",
                }
                assert model["target_key"] == targets[expected["original_target"]], key
                presets = {
                    "M1_LINEAR": "expanding_daily_ridge_alpha10_v1",
                    "M2_SHALLOW_LGBM": "expanding_daily_lightgbm_shallow_50_v1",
                    "M2_SHALLOW_LGBM_100": "expanding_daily_lightgbm_shallow_100_v1",
                }
                assert model["training_preset_key"] == presets[expected["original_model"]], key
        timing = branches.get("timing")
        wanted = expected["timing"]
        assert (timing is None) == (wanted is None), key
        if timing:
            if expected["market"] == "CN":
                assert timing["rule"] == wanted["rule"], key
                factor_id = wanted["signals"]["factors"][0]["factor_id"]
                frequency = wanted["frequencies"][0]
                exposure = wanted["triggered_target_exposure_percent"]
            else:
                factor_id, frequency = wanted["factor_id"], wanted["frequency"]
                exposure = wanted["triggered_exposure_percent"]
                rule = timing["rule"]
                assert rule["risk_map"] == wanted["risk_map"], key
                assert rule["minimum_reference_observations"] == wanted["reference_observations"], (
                    key
                )
                assert float(rule["entry_percentile"]) == wanted["entry"], key
                assert float(rule["exit_percentile"]) == wanted["exit"], key
            assert timing["frequencies"] == [frequency], key
            assert float(timing["triggered_target_exposure_percent"]) == float(exposure), key
            assert [f["factor_id"] for f in timing["signals"]["factors"]] == [factor_id], key
            assert timing["signals"]["factors"][0]["transforms"] == [], key
        assert {b["cost_profile_key"] for b in detail["backtests"]} == {
            "standard_10bps_per_side",
            "stress_20bps_per_side",
        }, key
        recommendation = detail["current_recommendation"]
        result = {
            "product_key": key,
            "status": "awaiting_recommendation",
            "summary": summary,
            "configuration": configuration,
            "cost_profiles": [b["cost_profile_key"] for b in detail["backtests"]],
        }
        if recommendation:
            assert recommendation["product_version_id"] == summary["active_product_version_id"], key
            assert datetime.fromisoformat(
                recommendation["data_known_at"]
            ) <= datetime.fromisoformat(recommendation["decision_cutoff_at"]), key
            members = recommendation["members"]
            assert abs(sum(float(m["target_weight"]) for m in members) - 1) < 1e-9, key
            assert all(float(m["target_weight"]) >= 0 for m in members), key
            result.update(status="verified", recommendation=recommendation)
        results.append(result)
    complete = all(r["status"] == "verified" for r in results)
    (ROOT / "reports/v0.26/s6-product-matrix.json").write_text(
        json.dumps(
            {"status": "passed" if complete else "in_progress", "items": results},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(json.dumps([{k: r[k] for k in ("product_key", "status")} for r in results]))
    if not complete and not args.allow_partial:
        raise SystemExit("all_fifteen_frontend_products_must_pass")


if __name__ == "__main__":
    main()
