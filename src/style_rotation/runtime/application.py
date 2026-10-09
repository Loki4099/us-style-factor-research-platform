"""Activated application composition, preserving accepted data and evidence roots."""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import cast

from fastapi import FastAPI

from style_rotation.config.current_release import (
    current_release_manifest,
    validate_current_release_repository,
)

ROOT = Path(__file__).resolve().parents[3]


def compose_active() -> FastAPI:
    activation = json.loads((ROOT / "deployment/active-runtime.json").read_text(encoding="utf-8"))
    if activation.get("development_runtime") == "v0.30":
        return compose_candidate()
    if activation.get("development_runtime") is not None:
        raise ValueError("unknown_development_runtime")
    return _compose(candidate=False)


def compose_candidate(
    *,
    acquire_runtime_lease: bool = True,
    auto_update: bool | None = None,
    unified_inputs: bool = True,
) -> FastAPI:
    """Explicit isolated development runtime; never rewrites the active binding."""
    return _compose(
        candidate=True,
        acquire_runtime_lease=acquire_runtime_lease,
        auto_update=acquire_runtime_lease if auto_update is None else auto_update,
        unified_inputs=unified_inputs,
    )


def _compose(
    *,
    candidate: bool,
    acquire_runtime_lease: bool = True,
    auto_update: bool = False,
    unified_inputs: bool = False,
) -> FastAPI:
    if unified_inputs and not candidate:
        raise ValueError("unified_inputs_require_candidate_composition")
    if os.environ.get("STYLE_ROTATION_CANDIDATE_MANIFEST"):
        raise ValueError("active_runtime_rejects_candidate_override")
    current = current_release_manifest()
    validate_current_release_repository(ROOT)
    binding_path = "deployment/v030-runtime.json" if candidate else "deployment/active-runtime.json"
    activation = json.loads((ROOT / binding_path).read_text(encoding="utf-8"))
    if (
        activation["release_sha256"] != current.contract_release.manifest_sha256
        or Path(activation["checkout"]).resolve() != ROOT
        or activation["status"] != ("candidate" if candidate else "active")
    ):
        raise ValueError("active_runtime_binding_differs")
    DATABASE = activation["database_url"]
    OUTPUT = Path(activation["output_root"])
    if candidate:
        from sqlalchemy.engine import make_url

        url = make_url(DATABASE)
        if (
            url.database != "style_rotation_v030_candidate"
            or url.host not in {"localhost", "127.0.0.1"}
            or OUTPUT.resolve() != Path("C:/ProgramData/MigratoryBird/v030").resolve()
        ):
            raise ValueError("isolated_v030_binding_required")
    SOURCE = OUTPUT / "asset-data"
    os.environ.update(
        {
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
    from style_rotation.config.candidate_gate import (
        historical_deployment,
        validate_candidate_database,
    )
    from style_rotation.config.runtime_release import runtime_contract_release

    # Environment is bound before any cached Settings are consumed.
    from style_rotation.config.settings import get_settings
    from style_rotation.data.baseline import V024BaselineRepository
    from style_rotation.data.refresh.production_current import (
        ProductionCurrentRefreshBoundary,
        ProductionCurrentRefreshCommand,
        ProductionCurrentRefreshResult,
    )
    from style_rotation.factor.materialization import (
        FactorMaterializationService,
        _DatasetRevisionPublisher,
    )
    from style_rotation.factor.series import (
        FactorSeriesIdentity,
        FactorSeriesRevision,
        PostgresFactorSeriesRepository,
    )
    from style_rotation.persistence.session import create_postgres_engine
    from style_rotation.product.management import ProductManagementService, ProductSummary
    from style_rotation.product.promotion import ProductPromotionService
    from style_rotation.product.runtime import ProductRecommendationService

    get_settings.cache_clear()
    release = runtime_contract_release()
    document = historical_deployment(ROOT)
    engine = create_postgres_engine(DATABASE)
    validate_candidate_database(
        engine,
        release,
        document,
        expected_database=(
            "style_rotation_v030_candidate"
            if candidate
            else "style_rotation_v026_s6"
            if current.system_version == "0.26.0"
            else "style_rotation_v025_p1"
        ),
    )

    class RestoredSnapshotSeries(PostgresFactorSeriesRepository):
        # A copied SQL snapshot is not proof that its disposable cache files
        # exist. Cold-rebuild missing manifests; malformed readable files still fail.
        def readable(self, revision: FactorSeriesRevision | None) -> FactorSeriesRevision | None:
            if revision is None:
                return None
            if candidate and not revision.manifest_path.resolve().is_relative_to(OUTPUT.resolve()):
                return None
            try:
                with revision.manifest_path.open("rb") as f:
                    f.read(1)
            except (FileNotFoundError, PermissionError):
                return None
            return revision

        def find_compatible(self, **kwargs: object) -> FactorSeriesRevision | None:
            return self.readable(super().find_compatible(**kwargs))

        def find_parent(self, **kwargs: object) -> FactorSeriesRevision | None:
            return self.readable(super().find_parent(**kwargs))

        def find_lineage_parent(
            self,
            *,
            identity: FactorSeriesIdentity,
            activation_channel: str,
            required_start: date,
            required_end: date,
        ) -> FactorSeriesRevision | None:
            return self.readable(
                super().find_lineage_parent(
                    identity=identity,
                    activation_channel=activation_channel,
                    required_start=required_start,
                    required_end=required_end,
                )
            )

    factor_root = OUTPUT / "deployment-factor-cache"
    factors = FactorMaterializationService(
        cast(_DatasetRevisionPublisher, V024BaselineRepository(engine)),
        factor_root=factor_root,
        series_repository=RestoredSnapshotSeries(engine, factor_root=factor_root),
    )
    production = _production_runtime(
        engine, project_root=ROOT, factors=factors, unified_inputs=unified_inputs
    )
    refresh = ProductionCurrentRefreshCommand(
        ROOT,
        DATABASE,
        SOURCE / "production-current",
        history_start_session=date(2012, 5, 28),
        refresh_vix_reference=current.system_version in {"0.26.0", "0.30.0"},
    )

    class MarketRefresh:
        def ensure_current(self, activation_channel: str) -> ProductionCurrentRefreshResult:
            start = None if activation_channel.startswith("production_us_") else date(2012, 5, 28)
            return replace(refresh, history_start_session=start).ensure_current(activation_channel)

    market_refresh: ProductionCurrentRefreshBoundary
    if candidate:
        from style_rotation.runtime.continuous import PublishedRefresh

        market_refresh = PublishedRefresh(engine)
    else:
        market_refresh = MarketRefresh()
    parents = ProductRecommendationService(
        engine,
        compiler=production.compiler,
        framework_sessions=production.framework_sessions,
        run_contexts=production.run_contexts,
        factors=factors,
        signals=production.signals,
        product_root=OUTPUT / "product-evidence",
        production_refresh=market_refresh,
        unified_framework_inputs=unified_inputs,
    )
    timing = None
    internal_parent_keys = set(document["parents"])

    class ActiveProducts(ProductManagementService):
        def list(self) -> tuple[ProductSummary, ...]:
            return tuple(
                replace(
                    item,
                    description=(
                        "旧版内部依赖父产品；先退役引用它的产品。 " + (item.description or "")
                    ),
                )
                if item.product_key in internal_parent_keys
                else item
                for item in super().list()
            )

    management = ActiveProducts(engine, product_root=OUTPUT / "product-evidence")

    class Reader:
        def database_revision(self) -> str:
            with engine.connect() as c:
                return str(
                    c.execute(
                        text(
                            "SELECT alembic_revision FROM ops.database_baseline "
                            "WHERE release_key=:release_key "
                            "AND contract_release_sha256=:sha"
                        ),
                        {"sha": release.sha256, "release_key": current.release_key},
                    ).scalar_one()
                )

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
    app.state.runtime_engine = engine
    app.state.runtime_output = OUTPUT
    if candidate:
        from style_rotation.runtime.freshness import attach_freshness

        attach_freshness(app)
    lease = engine.connect()
    if acquire_runtime_lease and not lease.scalar(text("SELECT pg_try_advisory_lock(250018525)")):
        lease.close()
        engine.dispose()
        raise ValueError("another_v025_runtime_is_active")
    from style_rotation.runtime.local_pipeline import LocalPipeline

    local_pipeline = LocalPipeline(ROOT, OUTPUT) if candidate and auto_update else None
    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(active_app: FastAPI) -> AsyncIterator[None]:
        try:
            async with original_lifespan(active_app):
                if local_pipeline is not None:
                    local_pipeline.start()
                try:
                    yield
                finally:
                    if local_pipeline is not None:
                        import asyncio

                        await asyncio.to_thread(local_pipeline.close)
        finally:
            if acquire_runtime_lease:
                lease.execute(text("SELECT pg_advisory_unlock(250018525)"))
            lease.close()
            engine.dispose()

    app.router.lifespan_context = lifespan
    return app
