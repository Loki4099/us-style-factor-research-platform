from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pandas as pd
import psycopg
import pytest
from sqlalchemy.engine import make_url

from style_rotation.config.current_release import (
    current_contract_component_sha256,
    current_release_manifest,
)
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
)
from style_rotation.factor.materialization import (
    FactorMaterializationRequest,
    FactorMaterializationService,
)
from style_rotation.persistence.database import database_status, reset_database
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.persistence.v024_schema import v024_table_names

DATABASE_URL = os.getenv("STYLE_ROTATION_TEST_DATABASE_URL")
CONTRACT_RELEASE_SHA256 = current_release_manifest().contract_release.manifest_sha256
DATA_CONTRACT_SHA256 = current_contract_component_sha256("data_contracts")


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
        assert production_pool.eligible_security_sids == frozenset({security_sid})
        assert production_pool.binding("valuation_market").dataset_revision_id == revision_id
        loaded = asset_pools.load_dataset(
            production_pool,
            role="valuation_market",
            data_root=tmp_path,
        )
        assert len(loaded) == len(sessions)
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

        status = database_status(DATABASE_URL)
        assert status.current_revision == "20260904_003_wp42_factor_series"
        assert status.present_schemas == ("catalog", "data", "lineage", "ops")
        with psycopg.connect(psycopg_url) as connection:
            tables = {
                f"{schema}.{table}"
                for schema, table in connection.execute(
                    "SELECT schemaname,tablename FROM pg_tables "
                    "WHERE schemaname IN ('catalog','data','lineage','ops')"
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
            ).fetchone() == ("fb6f5640e2a5ae362b30b5a2ce090123645f14ed57a95db9c0255e0fc3aee5e3",)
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
            with pytest.raises(psycopg.errors.RaiseException, match="immutable_record"):
                connection.execute(
                    "UPDATE data.qualified_import_snapshot SET row_count=2 "
                    "WHERE import_snapshot_id=%s",
                    (import_id,),
                )
    finally:
        engine.dispose()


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
            "(security_sid,security_key,name,asset_class,instrument_type,status) "
            "VALUES (%s,'fixture-security','Fixture','equity','common_stock','active')",
            (security_sid,),
        )
        connection.execute(
            "INSERT INTO catalog.listing "
            "(listing_sid,security_sid,venue_mic,currency,calendar_key,valid_from) "
            "VALUES (%s,%s,'XNYS','USD','XNYS','2026-01-01')",
            (listing_sid, security_sid),
        )
        connection.execute(
            "INSERT INTO catalog.universe_definition VALUES "
            "(%s,'fixture-universe','reconstructed','{}',%s,now())",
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
            "INSERT INTO data.asset_pool_release "
            "(asset_pool_revision_id,usage_profile,activation_channel,"
            "universe_definition_id,membership_revision_id,data_binding_set_id,"
            "eligibility_revision_id,quality_gate_id,knowledge_cutoff_at,coverage_start,"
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
            "INSERT INTO data.research_eligibility_interval "
            "(asset_pool_revision_id,quality_gate_id,security_sid,listing_sid,"
            "effective_from,is_member,is_warmup_ready,is_selectable,is_tradable,"
            "valuation_state,reason_codes,source_data_binding_set_id) VALUES "
            "(%s,%s,%s,%s,'2026-01-01',true,true,true,true,'market','[]',%s)",
            (release_id, gate_id, security_sid, listing_sid, binding_id),
        )
