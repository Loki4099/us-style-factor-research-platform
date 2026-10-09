"""Read-only visibility into actual publication boundaries and durable workflow state."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from sqlalchemy import text

from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.ingestion.gaps import assess_release_gaps, research_gaps
from style_rotation.data.production import PRODUCTION_LANES
from style_rotation.data.status_review import review_member_status
from style_rotation.data.unified import UnifiedAssetData
from style_rotation.runtime.continuous import expected_session
from style_rotation.runtime.pipeline_worker import latest_due


class FreshnessInputs:
    """One response shares dependency resolution, never a cross-request freshness cache."""

    def __init__(self, engine):
        from style_rotation.product.run_revision import candidate_inputs

        self.engine = engine
        self.snapshot = candidate_inputs(engine, unified=True)
        self.scopes, self.results = {}, {}

    def resolve(self, configuration):
        from style_rotation.core.canonical import sha256_hexdigest
        from style_rotation.product.run_revision import candidate_inputs

        key = sha256_hexdigest(configuration)
        if key not in self.results:
            self.results[key] = candidate_inputs(
                self.engine,
                unified=True,
                configuration=configuration,
                snapshot=self.snapshot,
                scope_cache=self.scopes,
            )
        return self.results[key]


def attach_freshness(app: FastAPI) -> None:
    previous_routes = list(app.router.routes)
    engine = app.state.runtime_engine
    pools = AssetPoolService(engine)
    assets = UnifiedAssetData(engine, Path(app.state.runtime_output) / "asset-data")

    @app.get("/api/v2/pipeline-health")
    def pipeline_health() -> dict[str, Any]:
        # Liveness is independent of expensive product/dependency inspection.
        # A healthy worker may legitimately be waiting for source publication.
        with engine.connect() as connection:
            heartbeat = connection.scalar(text(
                "SELECT heartbeat_at FROM ops.pipeline_worker "
                "WHERE worker_key='v030-independent-worker'"
            ))
        return dict(
            worker_alive=bool(heartbeat and (datetime.now(UTC) - heartbeat).total_seconds() < 120),
            worker_heartbeat=heartbeat,
        )

    @app.get("/api/v2/data-freshness")
    def freshness() -> dict[str, Any]:
        lanes = []
        status_reviews = []
        unified = getattr(app.state.framework_sessions, "unified_inputs", False)
        inputs = FreshnessInputs(engine) if unified else None
        blocking_subjects = set()
        for key, lane in PRODUCTION_LANES.items():
            expected = expected_session(lane.market_key)
            production = pools.resolve(
                profile="production_current", activation_channel=lane.activation_channel
            )
            research = pools.resolve(
                profile="research_backtest", activation_channel=lane.research_source_channel
            )
            review = review_member_status(engine, assets, research, detailed=False)
            status_reviews.append(
                dict(lane=key, **{k: v for k, v in review.items() if k != "gaps"})
            )
            with engine.connect() as connection:
                assessment = assess_release_gaps(
                    connection,
                    research.universe_definition_id,
                    research.coverage_start,
                    max(research.coverage_end, production.coverage_end),
                    research.asset_states,
                )
            blocking_subjects.update(
                (str(research.universe_definition_id), r["security_sid"])
                for r in assessment["blocked"]
            )
            alignment = membership_alignment(engine, research) if key == "us_stock_sp500" else None
            observation_current = (
                membership_observation_current(engine, production, expected)
                if key == "us_stock_sp500"
                else True
            )
            lanes.append(
                dict(
                    lane=key,
                    market=lane.market_key,
                    membership_alignment=alignment,
                    expected_session=expected,
                    membership_observed_through=membership_observed_through(engine, production)
                    if key == "us_stock_sp500"
                    else None,
                    production_through=production.coverage_end,
                    research_through=research.coverage_end,
                    membership_observation_current=observation_current,
                    production_current=production.coverage_end >= expected,
                    research_current=research.coverage_end >= expected
                    and not assessment["blocked"]
                    and (
                        alignment is None
                        or (
                            alignment.get("coverage_verified", False)
                            and date.fromisoformat(alignment["verified_through"]) >= expected
                            and alignment["unified_revision"] == alignment["consumer_revision"]
                            and alignment["status"] == "matched"
                        )
                    ),
                    research_gap_assessment={k: len(v) for k, v in assessment.items()},
                )
            )
        with engine.connect() as c:
            gaps = research_gaps(c)
            worker = (
                c.execute(
                    text(
                        "SELECT heartbeat_at,current_task FROM ops.pipeline_worker "
                        "WHERE worker_key='v030-independent-worker'"
                    )
                )
                .mappings()
                .first()
            )
            tasks = [
                dict(r)
                for r in c.execute(
                    text(
                        "SELECT * FROM (SELECT DISTINCT ON (kind,subject) "
                        "kind,subject,state,attempts,updated_at,next_attempt_at,failure_code "
                        "FROM ops.pipeline_task ORDER BY kind,subject,updated_at DESC) latest "
                        "WHERE state IN ('running','retry','blocked') "
                        "ORDER BY updated_at DESC LIMIT 30"
                    )
                ).mappings()
            ]
            membership = (
                c.execute(
                    text(
                        "SELECT state,updated_at,failure_code,result FROM ops.pipeline_task "
                        "WHERE kind='membership' AND subject='sp500_official' "
                        "ORDER BY updated_at DESC LIMIT 1"
                    )
                )
                .mappings()
                .first()
            )
            rolling = [
                dict(r)
                for r in c.execute(
                    text(
                        "SELECT DISTINCT ON (r.product_key) r.product_key,r.product_version_id,"
                        "r.input_fingerprint,r.coverage_end,r.created_at "
                        "FROM product.rolling_backtest r "
                        "JOIN product.product_definition d ON d.product_key=r.product_key "
                        "JOIN product.deployment dep USING(product_definition_id) "
                        "WHERE r.product_version_id=dep.deployed_product_version_id "
                        "ORDER BY r.product_key,r.created_at DESC"
                    )
                ).mappings()
            ]
        for record in rolling:
            record["inputs_current"] = rolling_inputs_current(
                engine,
                record,
                unified=unified,
                input_batch=inputs,
            )
        return dict(
            publication_batches=list(
                __import__("style_rotation.data.publication_readiness", fromlist=["generations"])
                .generations(engine)
                .values()
            ),
            mode="v0.30-development",
            input_architecture="unified_asset_dimensions"
            if getattr(app.state.framework_sessions, "unified_inputs", False)
            else "compatibility",
            as_of=datetime.now(UTC),
            lanes=lanes,
            unified_status_reviews=status_reviews,
            membership_monitor=dict(membership) if membership else None,
            products=product_freshness(
                engine,
                app.state.runtime_output,
                unified=unified,
                input_batch=inputs,
            ),
            tasks=tasks,
            research_gaps=[
                g
                for g in gaps
                if (str(g["universe_definition_id"]), g["subject_key"]) in blocking_subjects
            ],
            source_gap_ledger=gaps,
            rolling_backtests=rolling,
            worker_alive=bool(
                worker and (datetime.now(UTC) - worker["heartbeat_at"]).total_seconds() < 120
            ),
            worker_heartbeat=worker["heartbeat_at"] if worker else None,
        )

    @app.get("/api/v2/data-status-review")
    def detailed_status_review() -> dict[str, Any]:
        return dict(
            as_of=datetime.now(UTC),
            inventory_only=True,
            reviews=[
                dict(
                    lane=key,
                    **review_member_status(
                        engine,
                        assets,
                        pools.resolve(
                            profile="research_backtest",
                            activation_channel=lane.research_source_channel,
                        ),
                    ),
                )
                for key, lane in PRODUCTION_LANES.items()
            ],
        )

    @app.get("/api/v2/products/{product_key}/rolling-backtest")
    def rolling_backtest(product_key: str) -> dict[str, Any]:
        with engine.connect() as c:
            record = (
                c.execute(
                    text("""SELECT r.* FROM product.rolling_backtest r
                JOIN product.product_definition d ON d.product_key=r.product_key
                JOIN product.deployment dep USING(product_definition_id)
                WHERE r.product_key=:key AND r.product_version_id=dep.deployed_product_version_id
                ORDER BY r.created_at DESC LIMIT 1"""),
                    dict(key=product_key),
                )
                .mappings()
                .first()
            )
        if record is None:
            raise HTTPException(404, "rolling_backtest_not_ready")
        record = dict(record)
        path = Path(record["object_path"]).resolve()
        if not path.is_relative_to((app.state.runtime_output / "rolling-backtests").resolve()):
            raise HTTPException(409, "rolling_evidence_path_invalid")
        from style_rotation.runtime.rolling_artifact import read_summary

        try:
            summary = read_summary(path, record["content_hash"])
            if (
                summary["metadata"].get("product_version_id") != str(record["product_version_id"])
                or summary["metadata"].get("input_fingerprint") != record["input_fingerprint"]
            ):
                raise ValueError("rolling_summary_binding_differs")
            paths = summary["paths"]
        except LookupError as error:
            raise HTTPException(409, str(error)) from error
        except (ValueError, OSError) as error:
            raise HTTPException(409, "rolling_evidence_invalid") from error
        from style_rotation.product.management import ProductManagementService

        product = next(
            p
            for p in ProductManagementService(
                engine, product_root=app.state.runtime_output / "product-evidence"
            ).list()
            if p.product_key == product_key
        )
        lane = next(
            v
            for v in PRODUCTION_LANES.values()
            if v.activation_channel == product.production_activation_channel
        )
        expected = expected_session(lane.market_key)
        inputs_current = rolling_inputs_current(
            engine, record, unified=getattr(app.state.framework_sessions, "unified_inputs", False)
        )
        return dict(
            inputs_current=inputs_current,
            input_readiness=record.get("input_readiness", "ready"),
            input_wait_reason=record.get("input_wait_reason"),
            product_key=product_key,
            coverage_start=record["coverage_start"],
            coverage_end=record["coverage_end"],
            created_at=record["created_at"],
            expected_market_session=expected,
            market_current=record["coverage_end"] >= expected and inputs_current,
            paths=paths,
            evidence_sha256=record["content_hash"],
        )

    @app.get("/api/v2/products/{product_key}/rolling-backtest/evidence")
    def rolling_evidence(product_key: str) -> dict[str, Any]:
        from style_rotation.runtime.rolling_artifact import read_complete

        with engine.connect() as c:
            record = (
                c.execute(
                    text(
                        "SELECT r.* FROM product.rolling_backtest r "
                        "JOIN product.product_definition d ON d.product_key=r.product_key "
                        "JOIN product.deployment dep USING(product_definition_id) "
                        "WHERE r.product_key=:key "
                        "AND r.product_version_id=dep.deployed_product_version_id "
                        "ORDER BY r.created_at DESC LIMIT 1"
                    ),
                    dict(key=product_key),
                )
                .mappings()
                .first()
            )
        if record is None:
            raise HTTPException(404, "rolling_backtest_not_ready")
        path = Path(record["object_path"]).resolve()
        if not path.is_relative_to((app.state.runtime_output / "rolling-backtests").resolve()):
            raise HTTPException(409, "rolling_evidence_path_invalid")
        try:
            document = read_complete(path, record["content_hash"])
            if (
                document.get("product_version_id") != str(record["product_version_id"])
                or document.get("input_fingerprint") != record["input_fingerprint"]
            ):
                raise ValueError("rolling_evidence_binding_differs")
            return document
        except (ValueError, OSError) as error:
            raise HTTPException(409, "rolling_evidence_invalid") from error

    # The SPA mount is a catch-all, so extension APIs must precede it.
    app.router.routes[:] = app.router.routes[len(previous_routes) :] + previous_routes


def product_freshness(
    engine: Any, output_root: Path, *, unified=False, input_batch=None
) -> list[dict[str, Any]]:
    from style_rotation.core.canonical import sha256_hexdigest
    from style_rotation.experiment.framework_session import FrameworkDraft
    from style_rotation.product.management import ProductManagementService
    from style_rotation.product.signal_inputs import signal_candidate_inputs

    rows = []
    for product in ProductManagementService(
        engine, product_root=output_root / "product-evidence"
    ).list():
        if product.lifecycle_state != "active":
            continue
        with engine.connect() as c:
            configuration = c.scalar(
                text(
                    "SELECT resolved_configuration FROM product.product_version "
                    "WHERE product_version_id=:id"
                ),
                dict(id=product.active_product_version_id),
            )
        from style_rotation.product.execution_binding import execution_configuration

        configuration = execution_configuration(
            engine, product.active_product_version_id, configuration
        )
        if "framework_selection" not in configuration:
            continue
        selection = FrameworkDraft(selection=configuration["framework_selection"]).selection
        frequencies = [b.frequencies[0] for b in selection.branches]
        lane = next(
            v
            for v in PRODUCTION_LANES.values()
            if v.activation_channel == product.production_activation_channel
        )
        due = latest_due(lane.market_key, frequencies, expected_session(lane.market_key))
        input_current = True
        waiting_reason = None
        if unified:
            try:
                expected_inputs = signal_candidate_inputs(
                    engine,
                    unified=True,
                    configuration=configuration,
                    snapshot=input_batch.snapshot if input_batch is not None else None,
                    scope_cache=input_batch.scopes if input_batch is not None else None,
                    through=due,
                )
            except LookupError as error:
                expected_inputs = None
                waiting_reason = str(error)
            with engine.connect() as c:
                inputs = c.scalar(
                    text(
                        "SELECT r.input_document FROM product.recommendation_head h "
                        "JOIN ops.product_run r "
                        "ON r.product_recommendation_id=h.product_recommendation_id "
                        "WHERE h.product_version_id=:v AND r.status='completed' "
                        "ORDER BY r.finished_at DESC LIMIT 1"
                    ),
                    dict(v=product.active_product_version_id),
                )
            input_current = bool(
                inputs
                and expected_inputs is not None
                and sha256_hexdigest(inputs.get("catalog")) == sha256_hexdigest(expected_inputs)
            )
        rows.append(
            dict(
                recommendation_inputs_current=input_current,
                input_readiness="waiting" if waiting_reason else "ready",
                input_wait_reason=waiting_reason,
                product_key=product.product_key,
                market=lane.market_key,
                frequencies=frequencies,
                declared_monitoring_schedule=product.decision_schedule_key,
                expected_signal_session=due,
                recommendation_session=product.recommendation_decision_session,
                recommendation_current=bool(
                    product.recommendation_decision_session
                    and product.recommendation_decision_session >= due
                    and input_current
                ),
            )
        )
    return rows


def membership_alignment(engine, pool):
    """Compare consumer membership with the reconciled head over their shared date."""
    from style_rotation.data.membership_history import pin_membership

    try:
        canonical = pin_membership(engine, pool.universe_definition_id)
    except LookupError:
        return dict(status="unified_membership_head_missing")
    consumer = pin_membership(
        engine, pool.universe_definition_id, revision_id=pool.membership_revision_id
    )
    day = min(canonical.coverage_end, consumer.coverage_end)
    if day < max(canonical.coverage_start, consumer.coverage_start):
        return dict(status="no_shared_membership_window")
    from style_rotation.data.ingestion.membership_head import verified_member_through

    verified = verified_member_through(engine, canonical)
    accepted, used = set(canonical.members(day)), set(consumer.members(day))
    return dict(
        status=(
            "coverage_unverified"
            if verified < canonical.coverage_end
            else "matched"
            if accepted == used
            else "consumer_membership_differs"
        ),
        verified_through=str(verified),
        coverage_verified=verified >= canonical.coverage_end,
        compared_session=str(day),
        unified_through=str(canonical.coverage_end),
        unified_revision=str(canonical.membership_revision_id),
        consumer_revision=str(consumer.membership_revision_id),
        unified_count=len(accepted),
        consumer_count=len(used),
        missing_in_consumer=sorted(map(str, accepted - used)),
        extra_in_consumer=sorted(map(str, used - accepted)),
    )


def membership_observation_current(engine, pool, target):
    from style_rotation.data.current_membership import CURRENT_MEMBERSHIP_PARSER_POLICY

    with engine.connect() as c:
        observed = c.scalar(
            text(
                "SELECT coverage_end FROM data.membership_revision "
                "WHERE membership_revision_id=:r "
                "AND disclosure_document->>'parser_policy'=:policy"
            ),
            dict(r=pool.membership_revision_id, policy=CURRENT_MEMBERSHIP_PARSER_POLICY),
        )
    return observed is not None and observed >= target


def membership_observed_through(engine, pool):
    with engine.connect() as c:
        return c.scalar(
            text(
                "SELECT coverage_end FROM data.membership_revision WHERE membership_revision_id=:r"
            ),
            dict(r=pool.membership_revision_id),
        )


def rolling_inputs_current(engine, record, *, unified, configuration=None, input_batch=None):
    if not unified:
        return True
    from style_rotation.core.canonical import sha256_hexdigest
    from style_rotation.product.run_revision import candidate_inputs

    if configuration is None:
        with engine.connect() as c:
            configuration = c.scalar(
                text(
                    "SELECT resolved_configuration FROM product."
                    "product_version WHERE product_version_id=:v"
                ),
                dict(v=record["product_version_id"]),
            )
        from style_rotation.product.execution_binding import execution_configuration

        configuration = execution_configuration(engine, record["product_version_id"], configuration)
    try:
        expected = sha256_hexdigest(
            dict(
                heads=sha256_hexdigest(
                    input_batch.resolve(configuration)
                    if input_batch is not None
                    else candidate_inputs(engine, unified=True, configuration=configuration)
                ),
                version=record["product_version_id"],
                evidence_schema=7,
            )
        )
    except LookupError as error:
        if not str(error).startswith("data_publication_not_ready"):
            raise
        record["input_readiness"] = "waiting"
        record["input_wait_reason"] = str(error)
        return False
    record["input_readiness"] = "ready"
    return record["input_fingerprint"] == expected
