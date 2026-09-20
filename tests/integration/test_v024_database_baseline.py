from __future__ import annotations

import hashlib
import json
import os
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import psycopg
import pytest
from psycopg.types.json import Jsonb
from sqlalchemy.engine import make_url

from style_rotation.api.products import product_detail_response
from style_rotation.api.schemas import ApiContext
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.baseline import (
    DatasetAssessment,
    FixedMembershipRow,
    ProductionEligibilityRow,
    QualifiedImportManifest,
    ResearchAssetBinding,
    RevisionInput,
    V024BaselineRepository,
)
from style_rotation.data.contracts import DataContractsCatalog
from style_rotation.data.revision.contracts import publish_market_daily_revision
from style_rotation.experiment.run_context import (
    ResolvedRunInputs,
    ResolvedRunWindow,
    RunContextRequest,
    RunContextService,
    RunDatasetBinding,
)
from style_rotation.experiment.runtime import ExperimentTaskSnapshot
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
)
from style_rotation.model.runtime import ModelRunRequest
from style_rotation.persistence.database import database_status, reset_database
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.persistence.v024_schema import v024_table_names
from style_rotation.product.management import ProductManagementService
from style_rotation.product.persistence import ProductDefinitionSeed
from style_rotation.product.promotion import (
    ProductPromotionRequest,
    ProductPromotionService,
)
from style_rotation.product.runtime import (
    ProductRecommendationService,
    _ExecutedTarget,
    _ProductBinding,
)
from style_rotation.strategy.runtime import StrategyRunRequest

DATABASE_URL = os.getenv("STYLE_ROTATION_TEST_DATABASE_URL")
CONTRACT_RELEASE_SHA256 = hashlib.sha256(
    Path("v0.24/contract_release.v0.24.0.json").read_bytes()
).hexdigest()
DATA_CONTRACT_SHA256 = hashlib.sha256(
    Path("v0.24/catalogs/data_contracts.v0.24.0.json").read_bytes()
).hexdigest()


class _ResolvedPoolBoundary:
    def __init__(self, pool: object) -> None:
        self._pool = pool

    def resolve(self, **_kwargs: object) -> object:
        return self._pool

    def load_dataset(self, *_args: object, **_kwargs: object) -> pd.DataFrame:
        raise AssertionError("the integration fixture owns its already-resolved frames")


def _reset() -> str:
    assert DATABASE_URL is not None
    database_name = make_url(DATABASE_URL).database
    assert database_name is not None
    reset_database(DATABASE_URL, database_name, "test")
    return DATABASE_URL.replace("postgresql+psycopg://", "postgresql://", 1)


@pytest.mark.integration
@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
@pytest.mark.usefixtures("frozen_v024_runtime")
def test_v024_manual_history_and_provider_tail_share_one_guarded_revision_lane(
    tmp_path: Path,
) -> None:
    psycopg_url = _reset()
    assert DATABASE_URL is not None
    engine = create_postgres_engine(DATABASE_URL)
    repository = V024BaselineRepository(engine)
    catalog = DataContractsCatalog.model_validate_json(
        Path("v0.24/catalogs/data_contracts.v0.24.0.json").read_text(encoding="utf-8")
    )
    try:
        definitions = repository.register_dataset_definitions(
            catalog,
            contract_release_sha256=CONTRACT_RELEASE_SHA256,
            data_contract_sha256=DATA_CONTRACT_SHA256,
        )
        assert len(definitions) == 15

        payload = tmp_path / "reviewed-history.parquet"
        payload.write_bytes(b"reviewed-history-fixture")
        content_hash = hashlib.sha256(payload.read_bytes()).hexdigest()
        import_manifest = QualifiedImportManifest(
            source_system_key="migratorybird_v023_read_only",
            source_release_key="us_sp500_historical_daily_free_research_v1:8",
            source_schema_fingerprint="a" * 64,
            extraction_fingerprint="b" * 64,
            extracted_at=datetime(2026, 9, 3, tzinfo=UTC),
            knowledge_cutoff_at=datetime(2026, 8, 28, tzinfo=UTC),
            media_type="application/vnd.apache.parquet",
            byte_count=payload.stat().st_size,
            row_count=1,
            object_uri="objects/qualified-import/reviewed-history.parquet",
            content_hash=content_hash,
            reconciliation_document={
                "status": "reconciled",
                "canonical_adjusted_columns": "recomputed_under_v0.24",
            },
            approval_document={
                "review_status": "approved",
                "reviewed_by": "integration-test",
                "provider_raw_claim": False,
                "provider_pit_claim": False,
                "known_limitations": ["retrospective_price_snapshot"],
            },
        )
        import_id = repository.record_qualified_import(
            import_manifest,
            payload_path=payload,
        )
        repeated_import_id = repository.record_qualified_import(
            import_manifest.model_copy(
                update={
                    "extracted_at": datetime(2026, 9, 4, tzinfo=UTC),
                    "knowledge_cutoff_at": datetime(2026, 8, 29, tzinfo=UTC),
                }
            ),
            payload_path=payload,
        )
        assert repeated_import_id == import_id

        security_sid = uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-security")
        listing_sid = uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-listing")
        sessions = pd.bdate_range(end="2026-08-28", periods=15)
        ordinal = pd.Series(range(len(sessions)), dtype="float64")
        frame = pd.DataFrame(
            {
                "listing_sid": str(listing_sid),
                "security_sid": str(security_sid),
                "session_date": sessions,
                "open_adj": 100.0 + ordinal,
                "high_adj": 101.0 + ordinal,
                "low_adj": 99.0 + ordinal,
                "close_adj": 100.5 + ordinal,
                "adjustment_factor": 1.0,
                "volume_provider_split_normalized": 1_000_000.0 + ordinal,
                "source_as_of_at": datetime(2026, 9, 3, tzinfo=UTC),
            }
        ).set_index(["listing_sid", "session_date"])
        revision_manifest = publish_market_daily_revision(
            object_root=tmp_path / "objects",
            manifest_root=tmp_path / "manifests",
            dataset_key="market_daily_bar",
            frame=frame,
            generation_fingerprint="c" * 64,
            schema_fingerprint="d" * 64,
            cleaning_version_fingerprint="e" * 64,
            source_identity_by_subject={str(listing_sid): (content_hash,)},
        )
        revision_id = repository.publish_dataset_revision(
            revision_manifest,
            knowledge_cutoff_at=datetime(2026, 8, 28, tzinfo=UTC),
            inputs=(
                RevisionInput(
                    input_kind="qualified_import_snapshot",
                    input_id=import_id,
                    input_fingerprint=content_hash,
                    role="reviewed_history",
                    ordinal=0,
                ),
            ),
        )
        research_assessment_id = uuid.uuid4()
        repository.record_dataset_assessment(
            DatasetAssessment(
                quality_assessment_id=research_assessment_id,
                dataset_revision_id=revision_id,
                usage_profile="research_backtest",
                policy_key="daily_ohlcv_research_v0.24",
                policy_fingerprint="f" * 64,
                admission_status="passed",
                blocker_count=0,
                finding_document={"findings": []},
                disclosure_document={"historical_pit_claimed": False},
                assessed_at=datetime.now(UTC),
            )
        )
        repository.record_dataset_assessment(
            DatasetAssessment(
                quality_assessment_id=uuid.uuid4(),
                dataset_revision_id=revision_id,
                usage_profile="production_current",
                policy_key="daily_ohlcv_production_v0.24",
                policy_fingerprint="1" * 64,
                admission_status="blocked",
                blocker_count=1,
                finding_document={"findings": ["fixture_not_fresh"]},
                disclosure_document={"freshness": "blocked"},
                assessed_at=datetime.now(UTC),
            )
        )

        _seed_passing_research_asset_release(
            psycopg_url,
            security_sid=security_sid,
            listing_sid=listing_sid,
            revision_id=revision_id,
            dataset_assessment_id=research_assessment_id,
            qualified_import_id=import_id,
        )
        fixed_membership = repository.publish_fixed_membership(
            universe_key="us_etf_fixture",
            methodology_document={
                "selection": "fixed",
                "time_local_entry": "first_supported_market_session_per_security",
            },
            members=(
                FixedMembershipRow(
                    security_sid=security_sid,
                    effective_from=datetime(2026, 1, 1).date(),
                    effective_to=None,
                    source_fingerprint="9" * 64,
                ),
            ),
            knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
            coverage_end=datetime(2026, 8, 28).date(),
            qualified_import_snapshot_id=import_id,
        )
        assert not fixed_membership.reused
        assert repository.publish_fixed_membership(
            universe_key="us_etf_fixture",
            methodology_document={
                "selection": "fixed",
                "time_local_entry": "first_supported_market_session_per_security",
            },
            members=(
                FixedMembershipRow(
                    security_sid=security_sid,
                    effective_from=datetime(2026, 1, 1).date(),
                    effective_to=None,
                    source_fingerprint="9" * 64,
                ),
            ),
            knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
            coverage_end=datetime(2026, 8, 28).date(),
            qualified_import_snapshot_id=import_id,
        ).reused
        production_assessment_id = uuid.uuid4()
        repository.record_dataset_assessment(
            DatasetAssessment(
                quality_assessment_id=production_assessment_id,
                dataset_revision_id=revision_id,
                usage_profile="production_current",
                policy_key="daily_ohlcv_production_fixture_pass_v0.24",
                policy_fingerprint="2" * 64,
                admission_status="passed",
                blocker_count=0,
                finding_document={"findings": []},
                disclosure_document={"freshness": "fixture_current"},
                assessed_at=datetime.now(UTC),
            )
        )
        production_time = datetime.now(UTC)
        production = repository.publish_production_asset_pool(
            universe_definition_id=fixed_membership.universe_definition_id,
            membership_revision_id=fixed_membership.membership_revision_id,
            bindings=(
                ResearchAssetBinding(
                    dataset_role="valuation_market",
                    data_category="daily_ohlcv_market_bar",
                    dataset_key="market_daily_bar",
                    dataset_revision_id=revision_id,
                    quality_assessment_id=production_assessment_id,
                ),
            ),
            eligibility=(
                ProductionEligibilityRow(
                    security_sid=security_sid,
                    listing_sid=listing_sid,
                    is_current_member=True,
                    is_quotable=True,
                    is_tradable=True,
                    freshness_state="fresh",
                ),
            ),
            observed_at=production_time,
            knowledge_cutoff_at=production_time,
            coverage_start=date(2026, 1, 1),
            coverage_end=date(2026, 8, 28),
            disclosure_document={"fixture": True},
            activation_channel="production_us_etf_fixture",
        )
        assert (
            repository.compare_and_swap_asset_pool_head(
                usage_profile="production_current",
                activation_channel="production_us_etf_fixture",
                asset_pool_revision_id=production.asset_pool_revision_id,
                expected_generation=None,
            )
            == 1
        )
        release_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-asset-release")
        assert (
            repository.compare_and_swap_asset_pool_head(
                usage_profile="research_backtest",
                activation_channel="research_default",
                asset_pool_revision_id=release_id,
                expected_generation=None,
            )
            == 1
        )
        with pytest.raises(RuntimeError, match="compare_and_swap_conflict"):
            repository.compare_and_swap_asset_pool_head(
                usage_profile="research_backtest",
                activation_channel="research_default",
                asset_pool_revision_id=release_id,
                expected_generation=0,
            )

        asset_pools = AssetPoolService(engine)
        production_pool = asset_pools.resolve(
            profile="production_current",
            activation_channel="production_us_etf_fixture",
        )
        assert production_pool.head_generation == 1
        assert production_pool.available_security_sids == frozenset({security_sid})
        assert production_pool.binding("valuation_market").dataset_revision_id == revision_id
        loaded = asset_pools.load_dataset(
            production_pool,
            role="valuation_market",
            data_root=tmp_path,
        )
        assert len(loaded) == len(sessions)
        referenced = asset_pools.load_dataset(
            production_pool,
            role="valuation_market",
            data_root=tmp_path,
            reference_security_key="fixture-security",
        )
        assert len(referenced) == len(sessions)
        assert set(referenced["security_sid"].astype(str)) == {str(security_sid)}
        pinned = asset_pools.resolve(
            profile="production_current",
            activation_channel="production_us_etf_fixture",
            asset_pool_revision_id=production.asset_pool_revision_id,
        )
        assert pinned.asset_pool_revision_id == production_pool.asset_pool_revision_id
        assert pinned.head_generation is None
        research_pool = asset_pools.resolve(
            profile="research_backtest",
            activation_channel="research_default",
        )
        assert research_pool.profile == "research_backtest"

        # Exercise the Factor publisher against PostgreSQL, not only the unit
        # publisher double. The compact fixture intentionally reuses the one
        # exact input revision under all three required runtime roles.
        valuation_binding = research_pool.binding("valuation_market")
        factor_pool = replace(
            research_pool,
            bindings=tuple(
                replace(valuation_binding, dataset_role=role)
                for role in ("benchmark_market", "calendar", "valuation_market")
            ),
        )
        window = ResolvedRunWindow(
            requested_start=sessions[8].date(),
            requested_end=sessions[-1].date(),
            input_history_start=sessions[0].date(),
            first_factor_ready_session=sessions[5].date(),
            first_model_prediction_session=sessions[8].date(),
            first_decision_session=sessions[9].date(),
            first_execution_session=sessions[10].date(),
            last_valid_decision_session=sessions[-2].date(),
            last_valid_execution_session=sessions[-1].date(),
            result_end_session=sessions[-1].date(),
        )
        factor_context = RunContextService(
            _ResolvedPoolBoundary(factor_pool),
            project_root=Path(__file__).resolve().parents[2],
            data_root=tmp_path,
        ).resolve(
            RunContextRequest(
                profile="research_backtest",
                activation_channel="research_default",
                window=window,
                factor_dataset_ids=(),
            )
        )
        valuation = frame.reset_index()
        factor_inputs = ResolvedRunInputs(
            context=factor_context,
            frames={
                "benchmark_market": valuation,
                "calendar": pd.DataFrame(
                    {
                        "calendar_key": "XNYS",
                        "session_date": sessions,
                        "close_at_utc": pd.to_datetime(sessions).tz_localize("UTC")
                        + pd.Timedelta(hours=21),
                    }
                ),
                "valuation_market": valuation,
            },
        )
        factor_service = FactorMaterializationService.from_engine(
            engine,
            factor_root=tmp_path / "factor-cache",
        )
        factor_request = FactorMaterializationRequest(definition_ids=("core.total_return.w5",))
        published_factor = factor_service.materialize(factor_inputs, factor_request)
        reused_factor = factor_service.materialize(factor_inputs, factor_request)
        assert published_factor.reused is False
        assert reused_factor.reused is True
        assert published_factor.dataset_revision_ids == reused_factor.dataset_revision_ids
        assert published_factor.context.factor_dataset_ids == (
            published_factor.dataset_revision_ids
        )
        with pytest.raises(LookupError, match="no production_current"):
            asset_pools.resolve(
                profile="production_current",
                activation_channel="research_default",
            )

        promotion_snapshot = _promotion_snapshot(
            tmp_path,
            research_asset_pool_revision_id=release_id,
            benchmark_dataset_revision_id=revision_id,
            security_sid=security_sid,
        )
        promotion_service = ProductPromotionService(
            engine,
            product_root=tmp_path / "product-evidence",
        )
        selected_run_id = promotion_snapshot.result.cells[0].experiment_run_id
        promotion_request = ProductPromotionRequest(
            definition=ProductDefinitionSeed(
                product_key="integration_momentum",
                display_name="Integration Momentum",
                description="Product promotion integration fixture",
            ),
            source_experiment_run_id=selected_run_id,
            user_confirmation=True,
        )
        promoted = promotion_service.promote(promotion_snapshot, promotion_request)
        repeated = promotion_service.promote(promotion_snapshot, promotion_request)
        sibling = promotion_service.promote(
            promotion_snapshot,
            promotion_request.model_copy(
                update={
                    "definition": ProductDefinitionSeed(
                        product_key="integration_momentum_sibling",
                        display_name="Integration Momentum Sibling",
                    )
                }
            ),
        )
        assert promoted.reused is False
        assert repeated.reused is True
        assert repeated.product_version_id == promoted.product_version_id
        assert sibling.product_version_id != promoted.product_version_id
        assert sibling.evidence_fingerprint == promoted.evidence_fingerprint
        assert "retrospective_price_snapshot" in promoted.warning_codes
        with psycopg.connect(psycopg_url) as connection:
            assert connection.execute(
                "SELECT count(*) FROM product.research_evidence "
                "WHERE evidence_fingerprint=%s",
                (promoted.evidence_fingerprint,),
            ).fetchone() == (2,)
        assert (
            tmp_path
            / "product-evidence"
            / promoted.product_key
            / promoted.product_version_fingerprint
            / "manifest.json"
        ).is_file()

        management = ProductManagementService(
            engine,
            product_root=tmp_path / "product-evidence",
        )
        catalog = management.list()
        assert {item.product_key for item in catalog} == {
            "integration_momentum",
            "integration_momentum_sibling",
        }
        detail = management.get("integration_momentum", max_points=5)
        assert detail.summary.lifecycle_state == "not_activated"
        assert detail.summary.recommendation_state == "unavailable"
        assert {item.cost_profile_key for item in detail.backtests} == {
            "standard_10bps_per_side",
            "stress_20bps_per_side",
        }
        assert all(len(item.series) == 5 for item in detail.backtests)
        public_detail = product_detail_response(
            detail,
            context=ApiContext(system_version="0.24.0", read_only=False),
        )
        assert public_detail.summary.product_key == "integration_momentum"
        assert len(public_detail.backtests) == 2
        assert all(item.series for item in public_detail.backtests)
        updated = management.update_metadata(
            "integration_momentum",
            ProductDefinitionSeed(
                product_key="integration_momentum",
                display_name="Updated Integration Momentum",
                description="Updated without changing Product semantics",
            ),
        )
        assert updated.display_name == "Updated Integration Momentum"
        activated = management.activate(
            "integration_momentum",
            product_version_id=promoted.product_version_id,
            expected_generation=0,
        )
        assert activated.lifecycle_state == "active"
        suspended = management.suspend(
            "integration_momentum",
            expected_generation=activated.generation,
        )
        assert suspended.lifecycle_state == "suspended"
        management.retire(
            "integration_momentum_sibling",
            confirmation="integration_momentum_sibling",
        )
        management.retire(
            "integration_momentum_sibling",
            confirmation="integration_momentum_sibling",
        )
        assert {item.product_key for item in management.list()} == {
            "integration_momentum"
        }
        assert not (
            tmp_path / "product-evidence" / "integration_momentum_sibling"
        ).exists()

        product_ids = _seed_product_persistence(
            psycopg_url,
            research_asset_pool_revision_id=release_id,
            production_asset_pool_revision_id=production.asset_pool_revision_id,
            production_quality_gate_id=production.quality_gate_id,
            benchmark_dataset_revision_id=revision_id,
            security_sid=security_sid,
        )
        recommendation_service = ProductRecommendationService(
            engine,
            compiler=SimpleNamespace(),  # type: ignore[arg-type]
            run_contexts=SimpleNamespace(),  # type: ignore[arg-type]
            factors=SimpleNamespace(),  # type: ignore[arg-type]
            signals=SimpleNamespace(),  # type: ignore[arg-type]
            product_root=tmp_path / "product-evidence",
        )
        publication_session = date(2026, 9, 4)
        publication_execution = date(2026, 9, 7)
        publication_cutoff = datetime(2026, 9, 4, 21, tzinfo=UTC)
        product_binding = _ProductBinding(
            product_key="fixture_product",
            product_version_id=product_ids["version"],
            semantic_fingerprint="c" * 64,
            configuration={},
            warning_codes=("production_history_limited",),
        )
        product_run_id, reused = recommendation_service._start_run(
            product_binding,
            decision_session=publication_session,
            asset_pool_revision_id=production.asset_pool_revision_id,
        )
        assert reused is False
        target = _ExecutedTarget(
            model=SimpleNamespace(
                scores=pd.DataFrame(
                    [
                        {
                            "session_date": publication_session,
                            "security_sid": security_sid,
                            "score": 0.75,
                            "missing_reason": None,
                            "known_at": datetime(2026, 9, 4, 20, tzinfo=UTC),
                        }
                    ]
                ),
                fitted_states=(),
            ),
            strategy=SimpleNamespace(
                target_fingerprint="8" * 64,
                decisions=(
                    SimpleNamespace(
                        decision_session=publication_session,
                        execution_session=publication_execution,
                        candidates=(
                            SimpleNamespace(
                                security_sid=security_sid,
                                rank=1,
                                retained_by_buffer=False,
                            ),
                        ),
                        positions=(
                            SimpleNamespace(
                                security_sid=security_sid,
                                target_weight=1.0,
                            ),
                        ),
                    ),
                ),
            ),
            schedule=SimpleNamespace(
                schedule_id=uuid.uuid5(
                    uuid.NAMESPACE_URL, "v024-product-publication-schedule"
                ),
                decisions=(
                    SimpleNamespace(
                        decision_session=publication_session,
                        execution_session=publication_execution,
                        cutoff_at=publication_cutoff,
                    ),
                ),
            ),
            defense=None,
            asset_pool_revision_id=production.asset_pool_revision_id,
            quality_gate_id=production.quality_gate_id,
            input_revision_ids=(revision_id,),
            signal_transformation_fingerprint="9" * 64,
        )
        published_recommendation_id = recommendation_service._publish(
            product_binding,
            product_run_id=product_run_id,
            target=target,  # type: ignore[arg-type]
        )
        with psycopg.connect(psycopg_url) as connection:
            assert connection.execute(
                "SELECT product_recommendation_id,generation "
                "FROM product.recommendation_head WHERE product_version_id=%s",
                (product_ids["version"],),
            ).fetchone() == (published_recommendation_id, 2)
            assert connection.execute(
                "SELECT status,product_recommendation_id FROM ops.product_run "
                "WHERE product_run_id=%s",
                (product_run_id,),
            ).fetchone() == ("completed", published_recommendation_id)
            assert connection.execute(
                "SELECT count(*),sum(target_weight) "
                "FROM product.recommendation_member "
                "WHERE product_recommendation_id=%s",
                (published_recommendation_id,),
            ).fetchone() == (2, 1.0)
        with psycopg.connect(psycopg_url) as connection, pytest.raises(
            psycopg.errors.RaiseException,
            match="v024_product_version_requires_current_research_identity",
        ):
            connection.execute(
                "INSERT INTO product.product_version "
                "SELECT %s,product_definition_id,2,'different_product',"
                "contract_release_sha256,product_research_evidence_fingerprint,"
                "research_asset_pool_revision_id,factor_definition_ids,"
                "signal_transformation_fingerprints,model_family_and_preset_keys,"
                "strategy_and_defense_preset_keys,decision_schedule_key,"
                "backtest_policy_key,market_execution_environment_key,"
                "benchmark_policy_key,research_asset_selection_identity,"
                "production_usage_profile_key,production_activation_channel,"
                "production_asset_selection_identity,resolved_configuration,%s,now() "
                "FROM product.product_version WHERE product_version_id=%s",
                (uuid.uuid4(), "7" * 64, product_ids["version"]),
            )

        status = database_status(DATABASE_URL)
        assert status.current_revision == "20260909_017_release_freeze"
        assert status.present_schemas == ("catalog", "data", "lineage", "product", "ops")
        with psycopg.connect(psycopg_url) as connection:
            tables = {
                f"{schema}.{table}"
                for schema, table in connection.execute(
                    "SELECT schemaname,tablename FROM pg_tables "
                    "WHERE schemaname IN ('catalog','data','lineage','product','ops')"
                ).fetchall()
            }
            assert tables == set(v024_table_names())
            assert not any("v022" in table or "v023" in table for table in tables)
            assert connection.execute(
                "SELECT count(*) FROM data.dataset_quality_assessment WHERE dataset_revision_id=%s",
                (revision_id,),
            ).fetchone() == (3,)
            assert connection.execute(
                "SELECT count(*) FROM data.dataset_contract_attestation "
                "WHERE data_contract_sha256=%s",
                (DATA_CONTRACT_SHA256,),
            ).fetchone() == (15,)
            assert connection.execute(
                "SELECT count(*) FROM data.dataset_object_locator WHERE dataset_revision_id=%s",
                (revision_id,),
            ).fetchone() == (1,)
            assert connection.execute(
                "SELECT contract_release_sha256 FROM ops.database_baseline"
            ).fetchone() == (CONTRACT_RELEASE_SHA256,)
            indexes = {
                row[0]
                for row in connection.execute(
                    "SELECT indexname FROM pg_indexes WHERE schemaname='data'"
                ).fetchall()
            }
            assert {
                "ix_dataset_revision_partition_window",
                "ix_dataset_revision_partition_subject_scope",
                "ix_factor_series_revision_compatible",
                "ix_factor_series_revision_input_dataset",
            } <= indexes
            factor_rows = connection.execute(
                "SELECT s.factor_definition_id,r.factor_dataset_revision_id,h.generation "
                "FROM data.factor_series s "
                "JOIN data.factor_series_revision r USING (factor_series_id) "
                "JOIN data.factor_series_head h USING (factor_series_revision_id)"
            ).fetchall()
            assert factor_rows == [
                (
                    "core.total_return.w5",
                    published_factor.dataset_revision_ids[0],
                    1,
                )
            ]
            assert connection.execute(
                "SELECT lifecycle_state,generation FROM product.deployment "
                "WHERE product_definition_id=%s",
                (product_ids["definition"],),
            ).fetchone() == ("active", 1)
            assert connection.execute(
                "SELECT count(*) FROM product.research_evidence_partition "
                "WHERE product_research_evidence_id=%s",
                (product_ids["evidence"],),
            ).fetchone() == (2,)
            assert connection.execute(
                "SELECT warning_codes FROM product.recommendation "
                "WHERE product_recommendation_id=%s",
                (product_ids["recommendation"],),
            ).fetchone() == (["production_history_limited"],)
            with pytest.raises(psycopg.errors.RaiseException, match="immutable_record"):
                connection.execute(
                    "UPDATE data.qualified_import_snapshot SET row_count=2 "
                    "WHERE import_snapshot_id=%s",
                    (import_id,),
                )
        with psycopg.connect(psycopg_url) as connection:
            connection.execute(
                "DELETE FROM product.product_definition WHERE product_definition_id=%s",
                (product_ids["definition"],),
            )
        with psycopg.connect(psycopg_url) as connection:
            assert connection.execute(
                "SELECT count(*) FROM product.product_version WHERE product_version_id=%s",
                (product_ids["version"],),
            ).fetchone() == (0,)
            assert connection.execute(
                "SELECT count(*) FROM product.recommendation "
                "WHERE product_recommendation_id=%s",
                (product_ids["recommendation"],),
            ).fetchone() == (0,)
            assert connection.execute(
                "SELECT count(*) FROM ops.product_run WHERE product_run_id=%s",
                (product_ids["run"],),
            ).fetchone() == (0,)
            assert connection.execute(
                "SELECT count(*) FROM catalog.security WHERE security_sid=%s",
                (security_sid,),
            ).fetchone() == (1,)
    finally:
        engine.dispose()


def _promotion_snapshot(
    tmp_path: Path,
    *,
    research_asset_pool_revision_id: uuid.UUID,
    benchmark_dataset_revision_id: uuid.UUID,
    security_sid: uuid.UUID,
) -> ExperimentTaskSnapshot:
    model_request = ModelRunRequest(
        model_member_id="model.integration",
        family_key="deterministic_equal_weight",
        ordered_signal_definition_ids=("signal.integration",),
    )
    signal_manifest = tmp_path / "promotion-signal-manifest.json"
    signal_manifest.write_text(
        json.dumps(
            {
                "materialization_id": "signal-materialization-integration",
                "dataset_id": str(uuid.uuid5(uuid.NAMESPACE_URL, "promotion-signal-dataset")),
                "signal_bindings": [
                    {
                        "signal_definition_id": "signal.integration",
                        "source_factor_definition_id": "core.total_return.w5",
                        "source_factor_expression_fingerprint": "1" * 64,
                        "source_factor_dataset_id": str(benchmark_dataset_revision_id),
                        "ordered_transform_document": [
                            {"transform": "cs_rank", "direction": 1}
                        ],
                        "transformation_fingerprint": "2" * 64,
                        "axis": "security_panel",
                    }
                ],
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    sessions = pd.bdate_range("2026-08-17", periods=10)
    base_path = pd.DataFrame(
        {
            "session_date": sessions,
            "gross_nav": [1.0 + ordinal * 0.01 for ordinal in range(10)],
            "net_nav": [1.0 + ordinal * 0.009 for ordinal in range(10)],
            "benchmark_nav": [1.0 + ordinal * 0.005 for ordinal in range(10)],
            "buy_notional_fraction": [0.0, *([0.1] * 9)],
            "sell_notional_fraction": [0.0, *([0.05] * 9)],
            "gross_traded_fraction": [0.0, *([0.15] * 9)],
            "one_way_turnover": [0.0, *([0.075] * 9)],
            "transaction_cost_fraction": [0.0, *([0.001] * 9)],
        }
    )
    binding = RunDatasetBinding(
        dataset_role="benchmark_market",
        data_category="daily_ohlcv_market_bar",
        dataset_key="market_daily_bar",
        dataset_revision_id=benchmark_dataset_revision_id,
        revision_fingerprint="3" * 64,
        quality_assessment_id=uuid.uuid4(),
    )
    window = ResolvedRunWindow(
        requested_start=sessions[0].date(),
        requested_end=sessions[-1].date(),
        input_history_start=(sessions[0] - pd.Timedelta(days=30)).date(),
        first_factor_ready_session=(sessions[0] - pd.Timedelta(days=20)).date(),
        first_model_prediction_session=(sessions[0] - pd.Timedelta(days=1)).date(),
        first_decision_session=sessions[0].date(),
        first_execution_session=sessions[1].date(),
        last_valid_decision_session=sessions[-2].date(),
        last_valid_execution_session=sessions[-1].date(),
        result_end_session=sessions[-1].date(),
    )
    context = SimpleNamespace(
        run_context_id="4" * 64,
        contract_release_sha256=CONTRACT_RELEASE_SHA256,
        activation_channel="research_us_stock_sp500_historical",
        market_keys=("US",),
        instrument_families=("stock",),
        market_execution_environment_key="us_sp500_stock_v1",
        asset_selection_mode="all_pool",
        available_security_sids=(security_sid,),
        asset_pool_revision_id=research_asset_pool_revision_id,
        quality_gate_id=uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-asset-gate"),
        dataset_bindings=(binding,),
        window=window,
        binding=lambda role: binding,
        identity_document=lambda: {
            "run_context_id": "4" * 64,
            "asset_pool_revision_id": str(research_asset_pool_revision_id),
            "quality_gate_id": str(uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-asset-gate")),
        },
    )
    model = SimpleNamespace(
        request=model_request,
        score_dataset_id=uuid.uuid4(),
        score_fingerprint="5" * 64,
        training_context=SimpleNamespace(
            training_context_id=uuid.uuid4(),
            training_context_fingerprint="6" * 64,
        ),
    )
    schedule = SimpleNamespace(
        schedule_id=uuid.uuid4(),
        schedule_fingerprint="7" * 64,
        schedule_key="weekly",
    )
    cells = []
    target_fingerprint = "8" * 64
    for ordinal, cost in enumerate(
        ("standard_10bps_per_side", "stress_20bps_per_side")
    ):
        cell_id = uuid.uuid4()
        strategy_request = StrategyRunRequest(
            cell_request_id=cell_id,
            strategy_member_id="strategy.integration",
            model_member_id=model_request.model_member_id,
            variant_key="cross_section_rank_top_k_large_cap",
            preset_key="k10",
            research_mode="exploratory",
        )
        path = base_path.copy()
        if cost == "stress_20bps_per_side":
            path["net_nav"] = [1.0 + index * 0.008 for index in range(10)]
            path["transaction_cost_fraction"] = [0.0, *([0.002] * 9)]
        evaluation_id = uuid.uuid4()
        cells.append(
            SimpleNamespace(
                experiment_run_id=uuid.uuid4(),
                timing=None,
                strategy=SimpleNamespace(
                    target_fingerprint=target_fingerprint,
                    request=strategy_request,
                    source_model_request=model_request,
                    schedule=schedule,
                ),
                backtest=SimpleNamespace(
                    result_id=uuid.uuid4(),
                    result_fingerprint=f"{ordinal + 9:x}" * 64,
                    request=SimpleNamespace(cost_profile_key=cost),
                    daily_path=path,
                ),
                evaluation=SimpleNamespace(
                    evaluation_id=evaluation_id,
                    evaluation_fingerprint=f"{ordinal + 11:x}" * 64,
                    quality_status="passed",
                    metrics=pd.DataFrame(
                        [
                            {
                                "window_key": "full_history",
                                "scope": "strategy",
                                "metric_key": "cagr",
                                "value": 0.1,
                                "reason_code": None,
                                "observation_count": 10,
                            }
                        ]
                    ),
                    windows=pd.DataFrame(
                        [
                            {
                                "window_key": "full_history",
                                "availability_status": "eligible",
                                "requested_start": sessions[0].date(),
                                "requested_end": sessions[-1].date(),
                                "resolved_start": sessions[0].date(),
                                "resolved_end": sessions[-1].date(),
                                "observation_count": 10,
                            }
                        ]
                    ),
                ),
            )
        )
    task_id = uuid.uuid4()
    pipeline = SimpleNamespace(
        task_id=task_id,
        plan_fingerprint="d" * 64,
        context=context,
        factors=SimpleNamespace(
            materialization_id="factor-materialization-integration",
            factor_registry_fingerprint="e" * 64,
            definition_ids=("core.total_return.w5",),
            dataset_revision_ids=(benchmark_dataset_revision_id,),
        ),
        signals=SimpleNamespace(
            manifest_path=signal_manifest,
            materialization_id="signal-materialization-integration",
            dataset_id=uuid.uuid5(uuid.NAMESPACE_URL, "promotion-signal-dataset"),
        ),
        models=(model,),
        cells=tuple(cells),
        branch_failures=(),
        promotion_allowed=True,
    )
    now = datetime.now(UTC)
    return ExperimentTaskSnapshot(
        task_id=task_id,
        plan_fingerprint=pipeline.plan_fingerprint,
        status="completed",
        submitted_at=now,
        updated_at=now,
        events=(),
        result=pipeline,  # type: ignore[arg-type]
    )


def _seed_product_persistence(
    psycopg_url: str,
    *,
    research_asset_pool_revision_id: uuid.UUID,
    production_asset_pool_revision_id: uuid.UUID,
    production_quality_gate_id: uuid.UUID,
    benchmark_dataset_revision_id: uuid.UUID,
    security_sid: uuid.UUID,
) -> dict[str, uuid.UUID]:
    definition_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-product-definition-fixture")
    version_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-product-version-fixture")
    evidence_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-product-evidence-fixture")
    recommendation_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-product-recommendation-fixture")
    run_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-product-run-fixture")
    schedule_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-product-schedule-fixture")
    with psycopg.connect(psycopg_url) as connection:
        connection.execute(
            "INSERT INTO product.product_definition "
            "(product_definition_id,product_key,display_name,description) "
            "VALUES (%s,'fixture_product','Fixture Product','Persistence fixture')",
            (definition_id,),
        )
        connection.execute(
            "INSERT INTO product.product_version "
            "(product_version_id,product_definition_id,version_number,"
            "stable_product_key,contract_release_sha256,"
            "product_research_evidence_fingerprint,"
            "research_asset_pool_revision_id,factor_definition_ids,"
            "signal_transformation_fingerprints,model_family_and_preset_keys,"
            "strategy_and_defense_preset_keys,decision_schedule_key,backtest_policy_key,"
            "market_execution_environment_key,benchmark_policy_key,"
            "research_asset_selection_identity,production_activation_channel,"
            "production_asset_selection_identity,resolved_configuration,"
            "semantic_fingerprint) VALUES "
            "(%s,%s,1,'fixture_product',%s,%s,%s,%s,%s,%s,%s,'weekly',"
            "'daily_self_financing_total_return_v1','us_etf_v1','spy_total_return',"
            "%s,'production_us_etf_fixture',%s,%s,%s)",
            (
                version_id,
                definition_id,
                CONTRACT_RELEASE_SHA256,
                "a" * 64,
                research_asset_pool_revision_id,
                Jsonb(["core.total_return.w5"]),
                Jsonb(["b" * 64]),
                Jsonb(["ridge:default"]),
                Jsonb(["top_k:k1"]),
                Jsonb({"mode": "subset", "security_sids": [str(security_sid)]}),
                Jsonb({"mode": "subset", "security_sids": [str(security_sid)]}),
                Jsonb({"target_k": 1}),
                "c" * 64,
            ),
        )
        connection.execute(
            "INSERT INTO product.research_evidence "
            "(product_research_evidence_id,product_version_id,source_experiment_identity,"
            "source_plan_fingerprint,decision_schedule_key,"
            "market_execution_environment_key,benchmark_policy_key,"
            "benchmark_subject_security_key,benchmark_dataset_revision_id,coverage_start,"
            "coverage_end,manifest_uri,manifest_hash,row_count,resolved_configuration,"
            "metrics_document,evaluation_windows,lineage_document,warning_codes,"
            "evidence_fingerprint,promoted_at) VALUES "
            "(%s,%s,'experiment:fixture',%s,'weekly','us_etf_v1','spy_total_return',"
            "'v024:spy',%s,'2026-08-17','2026-08-28','product/fixture/manifest.json',"
            "%s,20,%s,%s,%s,%s,%s,%s,now())",
            (
                evidence_id,
                version_id,
                "d" * 64,
                benchmark_dataset_revision_id,
                "e" * 64,
                Jsonb({"target_k": 1}),
                Jsonb({"cagr": 0.1}),
                Jsonb({"full": ["2026-08-17", "2026-08-28"]}),
                Jsonb({"run_context_id": "f" * 64}),
                Jsonb(["historical_membership_retrospective"]),
                "a" * 64,
            ),
        )
        for cost, payload_hash in (
            ("standard_10bps_per_side", "1" * 64),
            ("stress_20bps_per_side", "2" * 64),
        ):
            connection.execute(
                "INSERT INTO product.research_evidence_partition "
                "(product_research_evidence_id,cost_profile_key,object_uri,payload_hash,"
                "row_count,coverage_start,coverage_end) VALUES "
                "(%s,%s,%s,%s,10,'2026-08-17','2026-08-28')",
                (evidence_id, cost, f"product/fixture/{cost}.parquet", payload_hash),
            )
        connection.execute(
            "INSERT INTO product.deployment "
            "(product_definition_id,deployed_product_version_id,lifecycle_state,generation,"
            "warning_codes,activated_at,updated_at) "
            "VALUES (%s,%s,'active',1,%s,now(),now())",
            (definition_id, version_id, Jsonb(["production_history_limited"])),
        )
        connection.execute(
            "INSERT INTO product.recommendation "
            "(product_recommendation_id,product_version_id,decision_session,"
            "decision_cutoff_at,data_known_at,published_at,effective_session,"
            "asset_pool_revision_id,quality_gate_id,schedule_id,"
            "signal_transformation_fingerprint,strategy_identity,warning_codes,"
            "recommendation_fingerprint) VALUES "
            "(%s,%s,'2026-08-28','2026-08-28 21:00:00+00',"
            "'2026-08-28 20:00:00+00','2026-08-28 21:05:00+00','2026-08-31',"
            "%s,%s,%s,%s,%s,%s,%s)",
            (
                recommendation_id,
                version_id,
                production_asset_pool_revision_id,
                production_quality_gate_id,
                schedule_id,
                "3" * 64,
                "4" * 64,
                Jsonb(["production_history_limited"]),
                "5" * 64,
            ),
        )
        connection.execute(
            "INSERT INTO product.recommendation_member "
            "(product_recommendation_id,member_role,member_key,security_sid,selected,"
            "retained_by_buffer,target_weight) "
            "VALUES (%s,'risk','risk:fixture',%s,true,false,1.0)",
            (recommendation_id, security_sid),
        )
        connection.execute(
            "INSERT INTO product.recommendation_head "
            "(product_version_id,product_recommendation_id,generation,activated_at) "
            "VALUES (%s,%s,1,now())",
            (version_id, recommendation_id),
        )
        connection.execute(
            "INSERT INTO ops.product_run "
            "(product_run_id,product_version_id,decision_session,run_fingerprint,status,"
            "requested_at,started_at,finished_at,asset_pool_revision_id,"
            "product_recommendation_id,attempt_count,fencing_token,warning_codes) "
            "VALUES (%s,%s,'2026-08-28',%s,'completed',now(),now(),now(),%s,%s,1,1,%s)",
            (
                run_id,
                version_id,
                "6" * 64,
                production_asset_pool_revision_id,
                recommendation_id,
                Jsonb(["production_history_limited"]),
            ),
        )
    return {
        "definition": definition_id,
        "version": version_id,
        "evidence": evidence_id,
        "recommendation": recommendation_id,
        "run": run_id,
    }


def _seed_passing_research_asset_release(
    psycopg_url: str,
    *,
    security_sid: uuid.UUID,
    listing_sid: uuid.UUID,
    revision_id: uuid.UUID,
    dataset_assessment_id: uuid.UUID,
    qualified_import_id: uuid.UUID,
) -> None:
    universe_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-universe")
    membership_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-membership")
    binding_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-binding")
    release_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-asset-release")
    gate_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-asset-gate")
    artifact_id = uuid.uuid5(uuid.NAMESPACE_URL, "v024-test-membership-artifact")
    with psycopg.connect(psycopg_url) as connection:
        connection.execute(
            "INSERT INTO lineage.artifact VALUES "
            "(%s,'membership_revision','fixture',%s,%s,NULL,'{}',now(),now())",
            (artifact_id, "2" * 64, "3" * 64),
        )
        connection.execute(
            "INSERT INTO catalog.security "
            "(security_sid,security_key,name,instrument_family,status) "
            "VALUES (%s,'fixture-security','Fixture','stock','active')",
            (security_sid,),
        )
        connection.execute(
            "INSERT INTO catalog.listing "
            "(listing_sid,security_sid,market_key,venue_mic,currency,calendar_key,valid_from) "
            "VALUES (%s,%s,'US','XNYS','USD','XNYS','2026-01-01')",
            (listing_sid, security_sid),
        )
        connection.execute(
            "INSERT INTO catalog.universe_definition VALUES "
            "(%s,'sp500_historical_free_research','reconstructed','{}',%s,now())",
            (universe_id, "4" * 64),
        )
        connection.execute(
            "INSERT INTO data.membership_revision "
            "(membership_revision_id,universe_definition_id,artifact_id,"
            "knowledge_cutoff_at,coverage_start,coverage_end,content_fingerprint,"
            "disclosure_document) VALUES (%s,%s,%s,now(),'2026-01-01',"
            "'2026-08-28',%s,'{}')",
            (membership_id, universe_id, artifact_id, "5" * 64),
        )
        connection.execute(
            "INSERT INTO lineage.artifact_dependency "
            "(artifact_dependency_id,artifact_id,depends_on_artifact_id,role,ordinal) "
            "SELECT %s,%s,artifact_id,'qualified_import',0 "
            "FROM data.qualified_import_snapshot WHERE import_snapshot_id=%s",
            (uuid.uuid4(), artifact_id, qualified_import_id),
        )
        connection.execute(
            "INSERT INTO data.universe_membership_interval "
            "(membership_revision_id,universe_definition_id,security_sid,effective_from,"
            "known_at,knowledge_class,source_fingerprint) "
            "VALUES (%s,%s,%s,'2026-01-01',now(),'evidence_backed_reconstruction',%s)",
            (membership_id, universe_id, security_sid, "6" * 64),
        )
        connection.execute(
            "INSERT INTO data.asset_pool_data_binding "
            "(data_binding_set_id,dataset_role,data_category,dataset_key,"
            "dataset_revision_id,usage_profile,requirement_level,quality_assessment_id) "
            "VALUES (%s,'valuation_market','daily_ohlcv_market_bar','market_daily_bar',"
            "%s,'research_backtest','required',%s)",
            (binding_id, revision_id, dataset_assessment_id),
        )
        connection.execute(
            "INSERT INTO data.asset_pool_data_binding "
            "(data_binding_set_id,dataset_role,data_category,dataset_key,"
            "dataset_revision_id,usage_profile,requirement_level,quality_assessment_id) "
            "VALUES (%s,'benchmark_market','daily_ohlcv_market_bar','market_daily_bar',"
            "%s,'research_backtest','required',%s)",
            (binding_id, revision_id, dataset_assessment_id),
        )
        connection.execute(
            "INSERT INTO data.asset_pool_release "
            "(asset_pool_revision_id,usage_profile,activation_channel,"
            "universe_definition_id,membership_revision_id,data_binding_set_id,"
            "profile_state_revision_id,quality_gate_id,knowledge_cutoff_at,coverage_start,"
            "coverage_end,release_fingerprint) VALUES "
            "(%s,'research_backtest','research_default',%s,%s,%s,%s,%s,now(),"
            "'2026-01-01','2026-08-28',%s)",
            (release_id, universe_id, membership_id, binding_id, release_id, gate_id, "7" * 64),
        )
        connection.execute(
            "INSERT INTO data.quality_gate_assessment "
            "(quality_gate_id,asset_pool_revision_id,usage_profile,policy_key,assessed_at,"
            "admission_status,blocker_count,disclosure_document,assessment_fingerprint) "
            "VALUES (%s,%s,'research_backtest','asset_pool_research_v0.24',now(),"
            "'passed',0,'{}',%s)",
            (gate_id, release_id, "8" * 64),
        )
        connection.execute(
            "INSERT INTO data.research_asset_state_interval "
            "(asset_pool_revision_id,quality_gate_id,security_sid,listing_sid,"
            "effective_from,is_member,has_usable_market_data,is_tradable,"
            "valuation_state,reason_codes,source_data_binding_set_id) VALUES "
            "(%s,%s,%s,%s,'2026-01-01',true,true,true,'market','[]',%s)",
            (release_id, gate_id, security_sid, listing_sid, binding_id),
        )
