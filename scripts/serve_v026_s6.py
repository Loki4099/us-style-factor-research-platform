"""Loopback S6 acceptance on the restored database and copied object roots only."""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "reports/v0.26/s6-runtime"


def compose():
    active = json.loads((ROOT / "deployment/active-runtime.json").read_bytes())
    database = active["database_url"].rsplit("/", 1)[0] + "/style_rotation_v026_s6"
    os.environ.update(
        STYLE_ROTATION_CANDIDATE_MANIFEST=str(
            ROOT / "v0.26/contracts/contract_release.v0.26.0.json"
        ),
        STYLE_ROTATION_DATABASE_URL=database,
        STYLE_ROTATION_DATA_ROOT=str(OUTPUT / "asset-data"),
        STYLE_ROTATION_FACTOR_CACHE_DIRECTORY=str(OUTPUT / "factor-cache"),
        STYLE_ROTATION_SIGNAL_CACHE_DIRECTORY=str(OUTPUT / "signal-cache"),
    )
    from sqlalchemy import create_engine, text

    from style_rotation.api.app import _production_runtime, create_app
    from style_rotation.catalog.asset_information import AssetInformationService
    from style_rotation.config.candidate_gate import validate_baseline
    from style_rotation.config.runtime_release import runtime_contract_release
    from style_rotation.config.settings import get_settings
    from style_rotation.product.management import ProductManagementService
    from style_rotation.product.promotion import ProductPromotionService
    from style_rotation.product.runtime import ProductRecommendationService

    get_settings.cache_clear()
    release = runtime_contract_release()
    engine = create_engine(database)
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT current_database()")) == "style_rotation_v026_s6"
        baseline = (
            connection.execute(
                text("SELECT * FROM ops.database_baseline WHERE release_key='MigratoryBird-v0.26'")
            )
            .mappings()
            .one()
        )
        validate_baseline(dict(baseline), release)
    production = _production_runtime(engine, project_root=ROOT)
    # Frozen source snapshots make the acceptance reproducible. Live refresh is
    # tested separately before activation; this runner cannot mutate formal heads.
    recommendations = ProductRecommendationService(
        engine,
        compiler=production.compiler,
        framework_sessions=production.framework_sessions,
        run_contexts=production.run_contexts,
        factors=production.factors,
        signals=production.signals,
        product_root=OUTPUT / "product-evidence",
    )

    class Reader:
        def database_revision(self):
            return baseline["alembic_revision"]

    return create_app(
        Reader(),
        static_directory=ROOT / "frontend/dist",
        asset_pools=production.asset_pools,
        asset_information=AssetInformationService(engine),
        experiment_tasks=production.tasks,
        experiment_compiler=production.compiler,
        framework_sessions=production.framework_sessions,
        product_management=ProductManagementService(
            engine, product_root=OUTPUT / "product-evidence"
        ),
        product_promotions=ProductPromotionService(
            engine, product_root=OUTPUT / "product-evidence"
        ),
        product_recommendations=recommendations,
    )


if __name__ == "__main__":
    from style_rotation.config.current_release import current_release_manifest

    if current_release_manifest().system_version == "0.26.0":
        raise SystemExit("Candidate service retired; use scripts/start-services.ps1 on port 8000.")
    import uvicorn

    uvicorn.run(compose(), host="127.0.0.1", port=8026, access_log=False)
