from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url

from style_rotation.api.app import _production_graph_suite_commands
from style_rotation.api.query import ArtifactQueryService
from style_rotation.catalog.asset_registry import (
    publish_asset_identities,
    publish_asset_registry,
)
from style_rotation.catalog.dynamic_universe import (
    DynamicUniversePublicationService,
    UniverseMemberSnapshotSeed,
    UniverseSnapshotSeed,
)
from style_rotation.catalog.scope import publish_research_scope
from style_rotation.data.bundle import (
    ReservePublicationService,
    publish_data_bundle,
    publish_reserve_model,
)
from style_rotation.data.calendar import CalendarPublicationService, XNYSCalendarGenerator
from style_rotation.data.publication import CanonicalDataPublicationService
from style_rotation.data.service import (
    SnapshotInput,
    SourceSnapshotService,
    publish_data_contracts,
)
from style_rotation.persistence.database import reset_database
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v022.draft_service import GraphDraftService
from style_rotation.v022.product_candidate import ProductCandidateService
from style_rotation.v022.product_decision_worker import ProductDecisionWorker
from style_rotation.v022.product_enrollment_command import (
    ProductEnrollmentCommand,
    ProductEnrollmentCommandService,
)
from style_rotation.v022.product_runtime import DecisionSessionInput
from style_rotation.v022.publication import CatalogPublicationContext, publish_catalog_release
from style_rotation.v022.suite_runtime_worker import SuiteRuntimeWorker
from style_rotation.v022.workspace_view import GraphWorkspacePreviewService

pytestmark = pytest.mark.integration
DATABASE_URL = os.getenv("STYLE_ROTATION_TEST_DATABASE_URL")
PROJECT_ROOT = Path(__file__).parents[2]
MANIFEST = (
    PROJECT_ROOT
    / "v0.22"
    / "catalogs"
    / "releases"
    / "catalog_release.v0.22.6.json"
)
CATALOG_CONTEXT = CatalogPublicationContext(
    actor_key="local_researcher",
    reviewer_actor="local_researcher",
    trusted_local_authorization_bootstrap=True,
)
ETF_ASSET_CONTEXT = "us_style_rotation_4_etf_sample_v1"
LARGE_CAP_ASSET_CONTEXT = "us_liquid_large_cap_300_pit_v1"
LARGE_CAP_SYMBOLS = (
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOGL",
    "META",
    "LLY",
    "AVGO",
    "JPM",
    "V",
    "XOM",
    "UNH",
    "MA",
    "COST",
    "WMT",
    "HD",
    "PG",
    "JNJ",
    "ORCL",
    "ADBE",
    "AMD",
    "ABNB",
    "ALNY",
    "GOOG",
    "AEP",
    "AMGN",
    "ADI",
    "AMAT",
    "APP",
    "ADSK",
    "ADP",
    "AXON",
    "BKR",
    "BKNG",
    "CDNS",
    "CHTR",
    "CTAS",
    "CSCO",
    "CCEP",
    "CTSH",
    "CMCSA",
    "CEG",
    "CPRT",
    "CSGP",
    "CRWD",
    "CSX",
    "DDOG",
    "DXCM",
    "FANG",
    "DASH",
)
FIVE_DIMENSION_VOTE_FEATURES = (
    "return_continuation__w120",
    "lagged_return_continuation__l252_s20",
    "ma_trend_strength__s50_l200",
    "ppo_trend_acceleration__f12_s26_g9",
    "short_return_reversal__w5",
    "rsi_mean_reversion__w14",
    "deep_drawdown_reversal__w60",
    "low_skew_premium__w60",
    "low_kurtosis_quality__w120",
    "low_volatility__w60",
    "low_downside_risk__w60",
    "drawdown_resilience__w120",
    "dollar_volume_attention__w20",
    "low_illiquidity_quality__w20",
)


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
@pytest.mark.parametrize(
    ("scenario_key", "asset_context_key", "selected_features", "configuration_events"),
    (
        (
            "representative",
            ETF_ASSET_CONTEXT,
            (
                "return_continuation__w120",
                "price_cross_above_ma__s1_l200",
                "low_illiquidity_quality__w20",
            ),
            (),
        ),
        (
            "catalog_parity",
            ETF_ASSET_CONTEXT,
            (
                "rsi_relative_strength__w14",
                "high_skew_regime__w60",
                "ppo_trend_acceleration__f12_s26_g9",
            ),
            (),
        ),
        (
            "single_signal_ma200",
            ETF_ASSET_CONTEXT,
            ("rsi_relative_strength__w14",),
            (
                ("select_aggregation_family", {"family_key": "single_signal_identity"}),
                ("deselect_aggregation_family", {"family_key": "flat_equal_weight_mean"}),
                ("select_defense", {"defense_key": "ma200_tiered_defense"}),
                ("deselect_defense", {"defense_key": "none"}),
            ),
        ),
        (
            "hierarchical_tail_distribution",
            ETF_ASSET_CONTEXT,
            ("low_skew_premium__w60", "low_kurtosis_quality__w120"),
            (
                ("select_aggregation_family", {"family_key": "hierarchical_weighted_mean"}),
                (
                    "set_aggregation_parameter_presets",
                    {
                        "family_key": "hierarchical_weighted_mean",
                        "preset_keys": ["legacy_dimension_equal_v1"],
                    },
                ),
                ("deselect_aggregation_family", {"family_key": "flat_equal_weight_mean"}),
            ),
        ),
        (
            "directional_equal_vote",
            ETF_ASSET_CONTEXT,
            FIVE_DIMENSION_VOTE_FEATURES,
            (
                ("select_aggregation_family", {"family_key": "directional_weighted_vote"}),
                (
                    "set_aggregation_parameter_presets",
                    {
                        "family_key": "directional_weighted_vote",
                        "preset_keys": ["legacy_equal_vote_v1"],
                    },
                ),
                ("deselect_aggregation_family", {"family_key": "flat_equal_weight_mean"}),
            ),
        ),
        (
            "directional_weighted_vote",
            ETF_ASSET_CONTEXT,
            FIVE_DIMENSION_VOTE_FEATURES,
            (
                ("select_aggregation_family", {"family_key": "directional_weighted_vote"}),
                (
                    "set_aggregation_parameter_presets",
                    {
                        "family_key": "directional_weighted_vote",
                        "preset_keys": ["legacy_weighted_vote_v1"],
                    },
                ),
                ("deselect_aggregation_family", {"family_key": "flat_equal_weight_mean"}),
            ),
        ),
        (
            "large_cap_k10",
            LARGE_CAP_ASSET_CONTEXT,
            ("rsi_relative_strength__w14",),
            (
                (
                    "set_strategy_parameter_presets",
                    {
                        "strategy_key": "cross_section_rank_top_k_large_cap_parity",
                        "preset_keys": ["k10"],
                    },
                ),
                (
                    "set_strategy_parameter_presets",
                    {
                        "strategy_key": "cross_section_rank_top_k_parity",
                        "preset_keys": [],
                    },
                ),
            ),
        ),
    ),
)
def test_graph_suite_reaches_typed_portfolio_result(
    tmp_path: Path,
    scenario_key: str,
    asset_context_key: str,
    selected_features: tuple[str, ...],
    configuration_events: tuple[tuple[str, dict[str, object]], ...],
) -> None:
    assert DATABASE_URL is not None
    database_name = make_url(DATABASE_URL).database
    assert database_name is not None
    reset_database(DATABASE_URL, database_name, "test")
    engine = create_postgres_engine(DATABASE_URL)
    try:
        _publish_runtime_inputs(engine)
        publish_catalog_release(engine, MANIFEST, context=CATALOG_CONTEXT)
        drafts = GraphDraftService(
            engine, GraphWorkspacePreviewService.from_manifest(MANIFEST)
        )
        draft = drafts.create(
            researcher_key=f"runtime_happy_path_{scenario_key}",
            draft_key=f"runtime_happy_path_{scenario_key}",
            name=f"v0.22 runtime happy path: {scenario_key}",
            idempotency_key=uuid.uuid4(),
            asset_context_key=asset_context_key,
        )
        selected = drafts.apply_event(
            draft.graph_draft_id,
            expected_revision=draft.revision,
            actor_key="runtime_happy_path",
            idempotency_key=uuid.uuid4(),
            event_type="batch_select_feature_occurrences",
            event={
                "occurrences": [
                    {"feature_key": feature_key, "stage_no": 3}
                    for feature_key in selected_features
                ]
            },
        ).snapshot
        for event_type, event in configuration_events:
            selected = drafts.apply_event(
                draft.graph_draft_id,
                expected_revision=selected.revision,
                actor_key="runtime_happy_path",
                idempotency_key=uuid.uuid4(),
                event_type=event_type,
                event=event,
            ).snapshot
        compiled = drafts.compile(
            draft.graph_draft_id,
            expected_revision=selected.revision,
            actor_key="runtime_happy_path",
            idempotency_key=uuid.uuid4(),
        )

        commands = _production_graph_suite_commands(
            engine, payload_directory=tmp_path / "payloads"
        )
        submitted = commands.submit(
            actor_key="runtime_happy_path",
            idempotency_key=uuid.uuid4(),
            compiled_research_graph_id=compiled.compiled_research_graph_id,
            suite_mode="exploratory",
        )
        queued = commands.status(submitted["research_suite_id"])
        assert submitted["status"] == queued["status"] == "materializing"
        assert queued["complete"] is False

        worker = SuiteRuntimeWorker(
            engine,
            payload_directory=tmp_path / "payloads",
            worker_key="runtime-happy-path-worker",
        )
        for _ in range(10):
            outcome = worker.run_once()
            if outcome.status == "completed":
                break
        else:
            raise AssertionError("v0.22 Suite worker did not complete the compiled DAG")
        status = commands.status(submitted["research_suite_id"])

        assert status["status"] == "completed"
        assert status["terminal"] == status["total"]
        public_results = commands.results(submitted["research_suite_id"])
        assert public_results["complete"] is True
        assert public_results["expected_result_count"] == 1
        assert public_results["result_count"] == 1
        assert public_results["results"][0]["quality_status"] == "passed"
        with engine.connect() as connection:
            result = connection.execute(
                text(
                    """
                    SELECT result.artifact_id AS result_artifact_id,
                           result.result_fingerprint,manifest.materialization_state,
                           result.quality_status
                      FROM experiment.v022_research_suite suite
                      JOIN experiment.v022_research_suite_graph_run_binding binding
                        ON binding.research_suite_id=suite.research_suite_id
                      JOIN workspace.v022_graph_work_consumer consumer
                        ON consumer.graph_run_id=binding.graph_run_id
                      JOIN workspace.v022_graph_work_item work
                        ON work.graph_work_item_id=consumer.graph_work_item_id
                       AND work.work_kind='portfolio_cell'
                      JOIN experiment.v022_portfolio_cell_runtime_result result
                        ON result.graph_work_item_id=consumer.graph_work_item_id
                      JOIN data.payload_manifest manifest
                        ON manifest.payload_manifest_id=result.payload_manifest_id
                     WHERE suite.research_suite_id=:suite
                    """
                ),
                {"suite": submitted["research_suite_id"]},
            ).mappings().one()
        assert len(result["result_fingerprint"]) == 64
        assert result["materialization_state"] == "materialized"
        assert result["quality_status"] == "passed"
        with engine.connect() as connection:
            evidence_id = connection.scalar(
                text(
                    "SELECT result_evidence_snapshot_id "
                    "FROM experiment.v022_result_evidence_snapshot "
                    "WHERE result_artifact_id=:result"
                ),
                {"result": result["result_artifact_id"]},
            )
        assert isinstance(evidence_id, uuid.UUID)
        if scenario_key == "representative":
            candidate_key = uuid.uuid4()
            candidates = ProductCandidateService(engine)
            candidate = candidates.promote(
                result_evidence_snapshot_id=evidence_id,
                actor_key="runtime_happy_path",
                idempotency_key=candidate_key,
                product_key="v022_runtime_happy_path_candidate",
                name="v0.22 runtime happy path candidate",
                description="Candidate-only Product identity integration fixture",
                version_number=1,
            )
            replay = candidates.promote(
                result_evidence_snapshot_id=evidence_id,
                actor_key="runtime_happy_path",
                idempotency_key=candidate_key,
                product_key="v022_runtime_happy_path_candidate",
                name="v0.22 runtime happy path candidate",
                description="Candidate-only Product identity integration fixture",
                version_number=1,
            )
            assert candidate["lifecycle"] == "candidate"
            assert candidate["reused"] is False
            assert replay["reused"] is True
            enrollment_key = uuid.uuid4()
            enrollment_command = ProductEnrollmentCommand(
                execution_version_id=uuid.UUID(candidate["execution_version_id"]),
                qualification_version_id=uuid.UUID(candidate["qualification_version_id"]),
                monitoring_policy_version_id=uuid.UUID(
                    candidate["monitoring_policy_version_id"]
                ),
                schedule_key="v022_runtime_happy_path_weekly",
                schedule_version_number=1,
                frequency="weekly",
                sessions=(
                    DecisionSessionInput(
                        date(2025, 3, 31), datetime(2025, 3, 31, 20, tzinfo=UTC)
                    ),
                    DecisionSessionInput(
                        date(2025, 4, 7), datetime(2025, 4, 7, 20, tzinfo=UTC)
                    ),
                ),
                oos_anchor_cutoff_at=datetime(2025, 3, 28, tzinfo=UTC),
                activation_effective_at=datetime(2025, 3, 28, tzinfo=UTC),
            )
            enrollments = ProductEnrollmentCommandService(engine)
            enrollment = enrollments.enroll(
                command=enrollment_command,
                actor_key="runtime_happy_path",
                idempotency_key=enrollment_key,
            )
            enrollment_replay = enrollments.enroll(
                command=enrollment_command,
                actor_key="runtime_happy_path",
                idempotency_key=enrollment_key,
            )
            assert enrollment["lifecycle"] == "active"
            assert enrollment["reused"] is False
            assert enrollment_replay["reused"] is True
            product_worker = ProductDecisionWorker(
                engine,
                payload_directory=tmp_path / "product-payloads",
                worker_key="runtime-happy-path-product",
            )
            product_decision = product_worker.run_once(
                observed_at=datetime(2025, 3, 31, 21, tzinfo=UTC)
            )
            assert product_decision.status == "completed"
            assert product_decision.product_decision_id is not None
            assert product_worker.run_once(
                observed_at=datetime(2025, 3, 31, 21, tzinfo=UTC)
            ).status == "idle"
            missing_product_decision = product_worker.run_once(
                observed_at=datetime(2025, 4, 7, 21, tzinfo=UTC)
            )
            assert missing_product_decision.status == "missing"
            assert missing_product_decision.reason == "input_data_unavailable_at_cutoff"
            assert product_worker.run_once(
                observed_at=datetime(2025, 4, 7, 21, tzinfo=UTC)
            ).status == "idle"
            with engine.connect() as connection:
                assert connection.scalar(
                    text("SELECT count(*) FROM product.v022_product_enrollment")
                ) == 1
                decisions = connection.execute(
                    text(
                        "SELECT decision_status,evidence_class,oos_eligible,"
                        "defense_decision_artifact_id,decision_document,quality_document "
                        "FROM product.v022_product_decision "
                        "ORDER BY created_at"
                    )
                ).mappings().all()
                monitoring = connection.execute(
                    text(
                        "SELECT health,eligible_decision_count,completed_decision_count,"
                        "missing_decision_count FROM product.v022_oos_monitoring_snapshot "
                        "ORDER BY known_at"
                    )
                ).mappings().all()
            assert len(decisions) == 2
            decision = decisions[0]
            assert decision["decision_status"] == "completed"
            assert decision["evidence_class"] == "prospective_oos"
            assert decision["oos_eligible"] is True
            assert decision["defense_decision_artifact_id"] is None
            assert decision["decision_document"]["market_price_basis"] == (
                "raw_open_at_execution"
            )
            assert decision["quality_document"]["market_price_mapping_required"] is True
            assert decisions[1]["decision_status"] == "missing"
            assert decisions[1]["decision_document"] == {
                "decision_session": "2025-04-07",
                "decision_cutoff_at": "2025-04-07T20:00:00+00:00",
            }
            assert len(monitoring) == 2
            assert monitoring[0]["health"] == "healthy"
            assert monitoring[1]["eligible_decision_count"] == 2
            assert monitoring[1]["completed_decision_count"] == 1
            assert monitoring[1]["missing_decision_count"] == 1
            detail = ArtifactQueryService(engine).v022_product_identity_detail(
                uuid.UUID(enrollment["product_enrollment_id"])
            )
            assert len(detail["decisions"]) == 2
            assert detail["decisions"][0]["decision_status"] == "missing"
            assert len(detail["monitoring_snapshots"]) == 2
    finally:
        engine.dispose()


def _publish_runtime_inputs(engine: Engine) -> None:
    publish_research_scope(
        engine, PROJECT_ROOT / "v0.2/catalogs/research_scope.v0.2.0.json"
    )
    asset_catalog = PROJECT_ROOT / "v0.21/catalogs/assets.v0.21.1.json"
    publish_asset_registry(engine, asset_catalog)
    publish_asset_identities(engine, asset_catalog)
    with engine.connect() as connection:
        large_cap_security_ids = tuple(
            connection.scalars(
                text(
                    "SELECT security_id FROM catalog.security "
                    "WHERE security_key=ANY(:keys) ORDER BY array_position(:keys,security_key)"
                ),
                {"keys": [symbol.lower() for symbol in LARGE_CAP_SYMBOLS]},
            )
        )
    assert len(large_cap_security_ids) == len(LARGE_CAP_SYMBOLS)
    universe_time = datetime(2024, 1, 1, 22, tzinfo=UTC)
    DynamicUniversePublicationService(engine).publish(
        methodology_key=LARGE_CAP_ASSET_CONTEXT,
        methodology_version=1,
        history_version=1,
        research_mode="exploratory",
        parameters={"fixture": "v022_large_cap_k10"},
        snapshots=(
            UniverseSnapshotSeed(
                rank_date=date(2024, 1, 1),
                data_cutoff_at=universe_time,
                published_at=universe_time,
                effective_session=date(2024, 1, 2),
                members=tuple(
                    UniverseMemberSnapshotSeed(security_id)
                    for security_id in large_cap_security_ids
                ),
            ),
        ),
    )
    publish_data_contracts(
        engine, PROJECT_ROOT / "v0.2/catalogs/data_contracts.v0.2.0.json"
    )
    generated = XNYSCalendarGenerator().generate(date(2024, 1, 2), date(2025, 3, 31))
    assert len(generated.sessions) > 260
    calendar = CalendarPublicationService(engine).publish(generated)
    snapshots = SourceSnapshotService(engine)
    fetched = datetime(2025, 4, 1, 1, 0, tzinfo=UTC)
    header = "session_date,Open,High,Low,Close,Adj Close,Volume,Dividends,Stock Splits\n"
    market_artifacts: list[uuid.UUID] = []
    for ordinal, symbol in enumerate(
        (
            "IWF",
            "IWD",
            "IWO",
            "IWN",
            "SPY",
            "IEF",
            "TLT",
            "TIP",
            "IAU",
            *LARGE_CAP_SYMBOLS,
        )
    ):
        rows = []
        for index, session in enumerate(generated.sessions):
            close = 100 + ordinal * 7 + index * 0.05 + (index % 13) * 0.03
            rows.append(
                f"{session.session_date},{close - 0.2:.6f},{close + 0.5:.6f},"
                f"{close - 0.5:.6f},{close:.6f},{close:.6f},"
                f"{1_000_000 + ordinal * 10_000 + index * 100},0,0\n"
            )
        market_artifacts.append(
            _source_snapshot(
                snapshots,
                symbol,
                (header + "".join(rows)).encode(),
                fetched + timedelta(microseconds=ordinal),
            )
        )
    first_day = generated.sessions[0].session_date - timedelta(days=3)
    final_day = generated.sessions[-1].session_date
    rate_rows = ["observation_date,DGS3MO\n"]
    current = first_day
    while current <= final_day:
        rate_rows.append(f"{current},4.00\n")
        current += timedelta(days=1)
    rate_artifact = _source_snapshot(
        snapshots,
        "DGS3MO",
        "".join(rate_rows).encode(),
        fetched + timedelta(microseconds=10),
    )
    canonical = CanonicalDataPublicationService(engine)
    market = canonical.publish_market(
        tuple(market_artifacts), calendar.artifact_id, version_number=1
    )
    rate = canonical.publish_rate(rate_artifact, version_number=1)
    _, reserve_model = publish_reserve_model(engine)
    reserve = ReservePublicationService(engine).publish(
        rate.artifact_id,
        calendar.artifact_id,
        reserve_model.artifact_id,
        version_number=1,
    )
    publish_data_bundle(
        engine,
        market.artifact_id,
        rate.artifact_id,
        reserve.artifact_id,
        calendar.artifact_id,
        version_number=1,
    )


def _source_snapshot(
    service: SourceSnapshotService,
    subject: str,
    payload: bytes,
    fetched_at: datetime,
) -> uuid.UUID:
    market = subject != "DGS3MO"
    return service.publish(
        SnapshotInput(
            series_key="us_etf_daily_market" if market else "dgs3mo_daily",
            series_version=1,
            snapshot_key=f"v022-runtime-{subject.lower()}-{fetched_at:%Y%m%dT%H%M%S%fZ}",
            requested_at=fetched_at - timedelta(seconds=1),
            fetched_at=fetched_at,
            as_of_at=fetched_at,
            media_type="text/csv",
            request_parameters={"tickers": subject} if market else {"id": subject},
            response_metadata={"fixture": True},
            raw_payload=payload,
        )
    ).artifact_id
