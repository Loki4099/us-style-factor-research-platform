"""Explicit eight-product v0.25 composition; never connects to the main database."""

from __future__ import annotations

import json
import os
from datetime import date
from uuid import UUID

from accept_v025_p1_product import DATABASE, MANIFEST, OUTPUT, ROOT, SOURCE


def compose():
    os.environ.update(
        {
            "STYLE_ROTATION_CANDIDATE_MANIFEST": str(MANIFEST),
            "STYLE_ROTATION_DATABASE_URL": DATABASE,
            "STYLE_ROTATION_DATA_ROOT": str(SOURCE),
            "STYLE_ROTATION_FACTOR_CACHE_DIRECTORY": str(OUTPUT / "deployment-factor-cache"),
            "STYLE_ROTATION_SIGNAL_CACHE_DIRECTORY": str(OUTPUT / "deployment-signal-cache"),
        }
    )
    from dataclasses import replace

    from sqlalchemy import text

    from style_rotation.api.app import _production_runtime, create_app
    from style_rotation.catalog.asset_information import AssetInformationService
    from style_rotation.config.runtime_release import runtime_contract_release
    from style_rotation.data.baseline import V024BaselineRepository
    from style_rotation.data.refresh.production_current import ProductionCurrentRefreshCommand
    from style_rotation.factor.materialization import FactorMaterializationService
    from style_rotation.factor.series import PostgresFactorSeriesRepository
    from style_rotation.persistence.session import create_postgres_engine
    from style_rotation.product.management import ProductManagementService
    from style_rotation.product.promotion import ProductPromotionService
    from style_rotation.product.rotation_scheduler import assemble_rotation_timing_service
    from style_rotation.product.runtime import ProductRecommendationService
    from style_rotation.product.timing_plan import TimingAnchorPlanFactory

    document = json.loads(
        (ROOT / "reports/v0.25/deployment-products.json").read_text(encoding="utf-8")
    )
    release = runtime_contract_release()
    assert document["release_sha256"] == release.sha256 and len(document["products"]) == 8
    engine = create_postgres_engine(DATABASE)
    with engine.connect() as c:
        assert c.scalar(text("SELECT current_database()")) == "style_rotation_v025_p1"

    class RestoredSnapshotSeries(PostgresFactorSeriesRepository):
        # A copied SQL snapshot is not proof that its disposable cache files
        # exist. Cold-rebuild missing manifests; malformed readable files still fail.
        def readable(self, revision):
            if revision is None:
                return None
            try:
                with revision.manifest_path.open("rb") as f:
                    f.read(1)
            except (FileNotFoundError, PermissionError):
                return None
            return revision

        def find_compatible(self, **kwargs):
            return self.readable(super().find_compatible(**kwargs))

        def find_parent(self, **kwargs):
            return self.readable(super().find_parent(**kwargs))

        def find_lineage_parent(self, **kwargs):
            return self.readable(super().find_lineage_parent(**kwargs))

    factor_root = OUTPUT / "deployment-factor-cache"
    factors = FactorMaterializationService(
        V024BaselineRepository(engine),
        factor_root=factor_root,
        series_repository=RestoredSnapshotSeries(engine, factor_root=factor_root),
    )
    production = _production_runtime(engine, project_root=ROOT, factors=factors)
    refresh = ProductionCurrentRefreshCommand(
        ROOT, DATABASE, SOURCE / "production-current", history_start_session=date(2012, 5, 28)
    )

    class MarketRefresh:
        def ensure_current(self, activation_channel):
            start = None if activation_channel.startswith("production_us_") else date(2012, 5, 28)
            return replace(refresh, history_start_session=start).ensure_current(activation_channel)

    market_refresh = MarketRefresh()
    parents = ProductRecommendationService(
        engine,
        compiler=production.compiler,
        run_contexts=production.run_contexts,
        factors=factors,
        signals=production.signals,
        product_root=OUTPUT / "product-evidence",
        production_refresh=market_refresh,
    )
    timing = assemble_rotation_timing_service(
        engine,
        product_version_ids=tuple(
            UUID(p["product_version_id"])
            for p in document["products"].values()
            if p["role"] == "overlay" and p["candidate_active"]
        ),
        product_root=OUTPUT / "product-evidence",
        refresh=market_refresh,
        run_contexts=production.run_contexts,
        factors=factors,
        plan_factory=TimingAnchorPlanFactory(production.asset_pools, SOURCE),
        parents=parents,
    )
    internal_parent_keys = set(document["parents"])

    class CandidateProducts(ProductManagementService):
        def list(self):
            return tuple(
                item for item in super().list() if item.product_key not in internal_parent_keys
            )

    management = CandidateProducts(engine, product_root=OUTPUT / "product-evidence")

    class Reader:
        def database_revision(self):
            with engine.connect() as c:
                return c.execute(
                    text(
                        "SELECT alembic_revision FROM ops.database_baseline "
                        "WHERE release_key='MigratoryBird-v0.25' "
                        "AND contract_release_sha256=:sha"
                    ),
                    {"sha": release.sha256},
                ).scalar_one()

    app = create_app(
        reader=Reader(),
        static_directory=ROOT / "frontend/dist",
        asset_pools=production.asset_pools,
        asset_information=AssetInformationService(engine),
        experiment_tasks=production.tasks,
        experiment_compiler=production.compiler,
        framework_sessions=production.framework_sessions,
        product_management=management,
        product_promotions=ProductPromotionService(
            engine, product_root=OUTPUT / "product-evidence"
        ),
        product_recommendations=parents,
        product_timing=timing,
    )
    return app, parents, timing, document


def main():
    from fastapi.testclient import TestClient

    app, parents, timing, document = compose()
    result = {"release_sha256": document["release_sha256"], "products": {}}
    for candidate, p in document["products"].items():
        if not p["candidate_active"]:
            result["products"][candidate] = {"status": "research_only_not_activated"}
            continue
        print("DAILY", p["product_key"], flush=True)
        if p["role"] == "overlay":
            run = timing.run_due(p["product_key"])
            result["products"][candidate] = {
                "status": "completed",
                "date": str(run.refreshed_session),
                "fingerprint": run.current.fingerprint,
                "effective_session": str(run.current.effective_session),
            }
        else:
            run = parents.run_due(
                p["product_key"], expected_product_version_id=UUID(p["product_version_id"])
            )
            assert run.status == "completed"
            result["products"][candidate] = {
                "status": run.status,
                "date": str(run.decision_session),
            }
        (ROOT / "reports/v0.25/deployment-daily.json").write_text(
            json.dumps(result, indent=2), encoding="utf-8"
        )
    app2, parents2, timing2, _ = compose()
    with TestClient(app2) as client:
        response = client.get("/api/v2/current/products")
        response.raise_for_status()
        for candidate, p in document["products"].items():
            response = client.get("/api/v2/current/products/" + p["product_key"])
            response.raise_for_status()
            if p["role"] == "overlay" and p["candidate_active"]:
                assert (
                    timing2.current(p["product_key"]).fingerprint
                    == result["products"][candidate]["fingerprint"]
                )
                response = client.post(
                    "/api/v2/current/products/" + p["product_key"] + "/timing/run",
                    params={"expected_product_version_id": p["product_version_id"]},
                )
                response.raise_for_status()
                assert response.json()["reused"]
    result["restart_api_repeat_passed"] = True
    (ROOT / "reports/v0.25/deployment-daily.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    print("ALL DAILY PRODUCTS AND RESTART VERIFIED", flush=True)


if __name__ == "__main__":
    main()
