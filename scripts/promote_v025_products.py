"""Promote only independently accepted v0.25 research into the isolated database."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

import accept_v025_full_history as replay
import pandas as pd
from accept_v025_p1_product import DATABASE, MANIFEST, OUTPUT, ROOT


def main():
    os.environ["STYLE_ROTATION_CANDIDATE_MANIFEST"] = str(MANIFEST)
    from sqlalchemy import text

    from style_rotation.catalog.products import current_product_registry
    from style_rotation.config.runtime_release import runtime_contract_release
    from style_rotation.experiment.runtime import ExperimentTaskSnapshot
    from style_rotation.persistence.session import create_postgres_engine
    from style_rotation.product.management import ProductManagementService
    from style_rotation.product.persistence import ProductDefinitionSeed
    from style_rotation.product.promotion import ProductPromotionRequest, ProductPromotionService
    from style_rotation.product.rotation_promotion import RotationPromotionRequest

    engine = create_postgres_engine(DATABASE)
    with engine.connect() as c:
        assert c.scalar(text("SELECT current_database()")) == "style_rotation_v025_p1"
    release = runtime_contract_release()
    accepted_root = ROOT / "reports/v0.25/full-history"
    accepted = json.loads((accepted_root / "acceptance.json").read_text(encoding="utf-8"))
    assert accepted["release_sha256"] == release.sha256
    assert accepted["status"] == "ACCEPTED_WITH_USER_AUTHORIZED_REFREEZE"
    products = current_product_registry().deployment_candidates
    product_root = OUTPUT / "product-evidence"
    promotions = ProductPromotionService(engine, product_root=product_root)
    management = ProductManagementService(engine, product_root=product_root)
    parent_ids = {}
    report = {"release_sha256": release.sha256, "products": {}, "parents": {}}
    destination = ROOT / "reports/v0.25/deployment-products.json"
    replay.REPORT = OUTPUT / "deployment-replay"

    def save():
        destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    def publish(candidate, result, key, role, parent_id=None, materialized=None, sid=None):
        for cell in result.cells:
            cost = 10 if cell.backtest.request.cost_profile_key.startswith("standard") else 20
            if role == "overlay" or candidate.timing is None:
                artifacts = accepted["products"][candidate.product_key]["costs"][str(cost)][
                    "artifacts"
                ]
                expected = next(
                    Path(v["path"]) for n, v in artifacts.items() if n.startswith("daily-path")
                )
            else:
                lane = (
                    "style_weekly" if candidate.parent.frequency == "weekly" else "industry_monthly"
                )
                label = (
                    "ridge"
                    if candidate.parent.training_preset_key
                    else f"ew{len(candidate.parent.factor_definition_ids)}"
                )
                expected = (
                    accepted_root
                    / f"{lane}-{label}-k{candidate.parent.top_k}"
                    / cell.backtest.request.cost_profile_key
                    / "daily-path.parquet"
                )
            old = pd.read_parquet(expected)
            check = replay.compare(
                cell.backtest.daily_path,
                old,
                ["session_date"],
                ["net_nav", "one_way_turnover", "transaction_cost_fraction", "reserve_weight"],
            )
            assert check["unmatched_rows"] == 0 and all(
                v["missing_mismatch"] == 0 and v["max_absolute_error"] <= 1e-10
                for v in check["values"].values()
            ), check
        parent = candidate.parent
        label = "Ridge" if parent.training_preset_key else f"EW{len(parent.factor_definition_ids)}"
        frequency_label = "风格周频" if parent.frequency == "weekly" else "行业月频"
        display = f"{frequency_label} {label} Top{parent.top_k}"
        if role == "overlay":
            timing_label = {
                "core.normalized_atr.w20": "NATR20",
                "core.realized_volatility.w126": "RV126",
                "core.amihud_illiquidity.w20": "Amihud20",
            }[candidate.timing.factor_definition_id]
            floor_label = "F50" if candidate.timing.method_key.endswith("f50") else "F0"
            display += f" · {timing_label} {floor_label}"
        elif candidate.timing is not None:
            display += " · 内部父策略"
        else:
            display += " · 无择时基线"
        start = "2018-04-17" if parent.frequency == "weekly" else "2018-11-14"
        description = (
            f"v0.25 候选；{candidate.deployment_grade}。"
            f"冻结经济评价窗口 {start} 至 2026-08-27；完整历史另行保留。"
            "择时缩放最近父目标，自融资执行，无净值补差。"
        )
        definition = ProductDefinitionSeed(
            product_key=key, display_name=display, description=description
        )
        with engine.connect() as c:
            exists = c.scalar(
                text("SELECT 1 FROM product.product_definition WHERE product_key=:key"),
                {"key": key},
            )
        if exists:
            management.update_metadata(key, definition)
        now = datetime.now(UTC)
        snapshot = ExperimentTaskSnapshot(
            result.task_id, result.plan_fingerprint, "completed", now, now, (), result=result
        )
        promoted = promotions.promote_rotation(
            snapshot,
            ProductPromotionRequest(
                definition=definition,
                source_experiment_run_id=result.cells[0].experiment_run_id,
                user_confirmation=True,
            ),
            rotation=RotationPromotionRequest(
                manifest_path=MANIFEST,
                candidate_key=candidate.product_key,
                role=role,
                parent_product_version_id=parent_id,
                anchor_security_sid=sid,
                timing_input_activation_channel="production_cn_etf_style9_plus_star1"
                if role == "overlay"
                else None,
            ),
            inputs=result.inputs,
            timing_factors=materialized,
        )
        active = candidate.deployment_grade != "RESEARCH_ONLY"
        if active:
            with engine.connect() as c:
                generation = c.scalar(
                    text(
                        "SELECT d.generation FROM product.deployment d "
                        "JOIN product.product_definition p USING(product_definition_id) "
                        "WHERE p.product_key=:key"
                    ),
                    {"key": key},
                )
            management.activate(
                key,
                product_version_id=promoted.product_version_id,
                expected_generation=generation or 0,
            )
        entry = {
            "product_key": key,
            "product_version_id": str(promoted.product_version_id),
            "candidate_key": candidate.product_key,
            "grade": candidate.deployment_grade,
            "role": role,
            "candidate_active": active,
            "evaluation_start": start,
            "parent_product_version_id": str(parent_id) if parent_id else None,
        }
        if role == "overlay" or candidate.timing is None:
            report["products"][candidate.product_key] = entry
        else:
            report["parents"][key] = entry
        save()
        print("PROMOTED", key, promoted.product_version_id, flush=True)
        return promoted.product_version_id

    def on_parent(parent, result):
        candidate = next(c for c in products if c.parent == parent)
        if candidate.timing is None:
            key = candidate.product_key.lower()
        else:
            family = "style_w_ridge" if parent.frequency == "weekly" else "industry_m_ew5"
            key = f"cn_etf_{family}_k{parent.top_k}_parent"
        parent_ids[parent.model_dump_json()] = publish(candidate, result, key, "parent")

    def on_overlay(candidate, result, materialized, sid):
        publish(
            candidate,
            result,
            candidate.product_key.lower(),
            "overlay",
            parent_ids[candidate.parent.model_dump_json()],
            materialized,
            sid,
        )

    replay.main(
        on_parent=on_parent,
        on_overlay=on_overlay,
        signal_cache_directory=OUTPUT / "deployment-signal-cache",
    )
    assert len(report["products"]) == 8
    report["status"] = "eight_products_promoted_candidate_only"
    save()


if __name__ == "__main__":
    main()
