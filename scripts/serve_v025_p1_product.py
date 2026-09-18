"""Review the accepted real P1 using the existing Product UI on loopback only."""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from uuid import UUID


def application():
    from style_rotation.config.current_release import current_release_manifest

    if current_release_manifest().system_version == "0.25.0":
        raise ValueError("candidate_entrypoint_retired_use_start_services")
    root = Path(__file__).resolve().parents[1]
    output = root / "data/v025-p1"
    database = (
        "postgresql+psycopg://style_rotation:style_rotation@127.0.0.1:55525/style_rotation_v025_p1"
    )
    os.environ.update(
        {
            "STYLE_ROTATION_CANDIDATE_MANIFEST": str(root / "v0.25/contract_release.v0.25.0.json"),
            "STYLE_ROTATION_DATABASE_URL": database,
            "STYLE_ROTATION_DATA_ROOT": str(output / "asset-data"),
            "STYLE_ROTATION_FACTOR_CACHE_DIRECTORY": str(output / "factor-cache"),
            "STYLE_ROTATION_SIGNAL_CACHE_DIRECTORY": str(output / "signal-cache"),
        }
    )
    from sqlalchemy import text

    from style_rotation.api.app import _production_runtime, create_app
    from style_rotation.config.runtime_release import runtime_contract_release
    from style_rotation.data.refresh.production_current import ProductionCurrentRefreshCommand
    from style_rotation.persistence.session import create_postgres_engine
    from style_rotation.product.management import ProductManagementService
    from style_rotation.product.rotation_scheduler import assemble_rotation_timing_service
    from style_rotation.product.runtime import ProductRecommendationService
    from style_rotation.product.timing_plan import TimingAnchorPlanFactory

    release = runtime_contract_release()
    accepted = json.loads((root / "reports/v0.25/p1-real-chain.json").read_text("utf-8"))
    if accepted["release"] != release.sha256 or not accepted["restart_and_api_repeat_passed"]:
        raise ValueError("candidate_product_requires_current_real_chain_acceptance")
    engine = create_postgres_engine(database)
    production = _production_runtime(engine, project_root=root)
    product_root = output / "product-evidence"
    refresh = ProductionCurrentRefreshCommand(
        root,
        database,
        output / "asset-data/production-current",
        history_start_session=date(2012, 5, 28),
    )
    parents = ProductRecommendationService(
        engine,
        compiler=production.compiler,
        run_contexts=production.run_contexts,
        factors=production.factors,
        signals=production.signals,
        product_root=product_root,
        production_refresh=refresh,
    )
    timing = assemble_rotation_timing_service(
        engine,
        product_version_ids=(UUID(accepted["product_version_id"]),),
        product_root=product_root,
        refresh=refresh,
        run_contexts=production.run_contexts,
        factors=production.factors,
        plan_factory=TimingAnchorPlanFactory(production.asset_pools, output / "asset-data"),
        parents=parents,
    )

    class CandidateDatabaseReader:
        def database_revision(self):
            with engine.connect() as connection:
                return connection.execute(
                    text(
                        "SELECT alembic_revision FROM ops.database_baseline "
                        "WHERE release_key='MigratoryBird-v0.25' "
                        "AND contract_release_sha256=:sha"
                    ),
                    {"sha": release.sha256},
                ).scalar_one()

    return create_app(
        reader=CandidateDatabaseReader(),
        static_directory=root / "frontend/dist",
        asset_pools=production.asset_pools,
        experiment_tasks=production.tasks,
        experiment_compiler=production.compiler,
        framework_sessions=production.framework_sessions,
        product_management=ProductManagementService(engine, product_root=product_root),
        product_recommendations=parents,
        product_timing=timing,
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(application(), host="127.0.0.1", port=18525)
