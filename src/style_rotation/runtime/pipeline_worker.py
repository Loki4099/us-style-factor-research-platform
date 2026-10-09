"""Independent, restartable candidate acquisition and strategy workflow worker."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.asset_pool import AssetPoolService
from style_rotation.data.ingestion.research import publish_research_tail
from style_rotation.data.production import PRODUCTION_LANES, ProductionLane
from style_rotation.data.universe_identity import DATED_MEMBERSHIP_MODES
from style_rotation.runtime.continuous import expected_session, refresh_lane, refresh_vix

WORKER_KEY = "v030-independent-worker"
LOCK_ID = 300029001


def retry_delay(attempts: int) -> int:
    return (60, 300, 900, 3600, 21600)[min(max(attempts - 1, 0), 4)]


def acquisition_fingerprint(lane_key, target, *, recheck_at=None):
    if recheck_at is not None:
        return sha256_hexdigest(
            dict(
                source=acquisition_fingerprint(lane_key, target),
                bucket=int(recheck_at.timestamp()) // 21600,
                policy="source_recheck_v3_numeric_r6",
            )
        )
    if lane_key != "us_stock_sp500":
        return str(target)
    from style_rotation.data.current_membership import CURRENT_MEMBERSHIP_PARSER_POLICY

    return sha256_hexdigest(
        dict(target=str(target), parser_policy=CURRENT_MEMBERSHIP_PARSER_POLICY)
    )


def latest_due(market: Any, frequencies: Any, through: Any) -> Any:
    from style_rotation.data.calendar import XNYSCalendarGenerator, XSHGCalendarGenerator
    from style_rotation.strategy.framework_runtime import _due

    generator = XSHGCalendarGenerator() if market == "CN" else XNYSCalendarGenerator()
    days = [
        s.session_date
        for s in generator.generate(
            through - timedelta(days=90), through + timedelta(days=20)
        ).sessions
    ]
    return max(
        d
        for d, n in zip(days[:-1], days[1:], strict=True)
        if d <= through and any(_due(d, n, frequency) for frequency in frequencies)
    )


class PipelineWorker:
    def __init__(self, app: Any, database_url: str) -> None:
        self.app = app
        self.engine = app.state.runtime_engine
        self.root = app.state.runtime_output
        self.database_url = database_url
        self.pools = AssetPoolService(self.engine)
        self.current: str | None = None
        self.stop = threading.Event()
        self.heartbeat_error = False
        self.active_tasks: dict[str, int] = {}
        self.active_lock = threading.Lock()
        self.workflow_lock = threading.Lock()
        from style_rotation.runtime.task_policy import computation_code_identity

        self.code_identity = computation_code_identity()

    def heartbeat(self) -> None:
        while not self.stop.is_set():
            try:
                with self.engine.begin() as c:
                    c.execute(
                        text("""INSERT INTO ops.pipeline_worker(worker_key,process_id,current_task)
                        VALUES (:worker,:pid,:task) ON CONFLICT(worker_key) DO UPDATE SET
                        heartbeat_at=now(),process_id=:pid,current_task=:task"""),
                        dict(worker=WORKER_KEY, pid=os.getpid(), task=self.current),
                    )
                    with self.active_lock:
                        active = dict(self.active_tasks)
                    for key, fence in active.items():
                        c.execute(
                            text(
                                "UPDATE ops.pipeline_task SET heartbeat_at=now() "
                                "WHERE task_key=:key AND state='running' AND fence=:fence"
                            ),
                            dict(key=key, fence=fence),
                        )
            except Exception:
                self.heartbeat_error = True
                self.stop.set()
            self.stop.wait(30)

    @contextmanager
    def workflow_slot(self, compute, timing):
        """Bound whole product workflows, including preparation and publication."""
        if not compute:
            yield
            return
        started = time.perf_counter()
        acquired = False
        try:
            while not self.stop.is_set():
                if self.workflow_lock.acquire(timeout=0.25):
                    acquired = True
                    break
            timing["workflow_queue_seconds"] += time.perf_counter() - started
            if not acquired or self.stop.is_set():
                raise RuntimeError("worker_stopped_waiting_for_workflow")
            yield
        finally:
            if acquired:
                self.workflow_lock.release()

    def task(
        self,
        kind: Any,
        subject: Any,
        fingerprint: Any,
        operation: Any,
        *,
        completed_is_valid=None,
        inputs_current=None,
    ) -> Any:
        if self.stop.is_set():
            raise RuntimeError("worker_lease_heartbeat_lost")
        from style_rotation.runtime.task_policy import (
            CURRENT_GUARD,
            TASK_TIMINGS,
            failure_state,
            maintenance_policy,
            require_current,
        )

        compute = kind in {"recommend", "backtest"}
        identity = dict(kind=kind, subject=subject, input=fingerprint)
        if compute:
            identity["code"] = self.code_identity
        maintenance = maintenance_policy(kind, subject)
        if maintenance:
            identity["maintenance_policy"] = maintenance
        key = sha256_hexdigest(identity)
        try:
            retry_completed = completed_is_valid is not None and not completed_is_valid()
        except Exception:
            # Invalid persisted evidence reopens this task; it must not crash the
            # scheduler before the normal operation can repair or report it.
            retry_completed = True
        with self.engine.begin() as c:
            if compute or maintenance:
                c.execute(
                    text("""UPDATE ops.pipeline_task SET state='superseded',
                    finished_at=now(),updated_at=now(),failure_code='newer_input_or_code'
                    WHERE kind=:kind AND subject=:subject AND task_key<>:key
                    AND state IN ('pending','retry','blocked')"""),
                    dict(kind=kind, subject=subject, key=key),
                )
            if retry_completed:
                c.execute(
                    text(
                        "UPDATE ops.pipeline_task SET state='pending',next_attempt_at=now(),"
                        "queued_at=now() "
                        "WHERE task_key=:key AND state='completed'"
                    ),
                    dict(key=key),
                )
            c.execute(
                text("""INSERT INTO ops.pipeline_task(task_key,kind,subject,input_fingerprint)
                VALUES (:key,:kind,:subject,:fp) ON CONFLICT DO NOTHING"""),
                dict(key=key, kind=kind, subject=subject, fp=fingerprint),
            )
            if compute or maintenance:
                c.execute(
                    text("""UPDATE ops.pipeline_task SET state='pending',
                    next_attempt_at=now(),queued_at=now(),updated_at=now()
                    WHERE task_key=:key AND state='superseded'"""),
                    dict(key=key),
                )
            job = (
                c.execute(
                    text("""UPDATE ops.pipeline_task SET state='running',attempts=attempts+1,
                fence=fence+1,heartbeat_at=now(),started_at=now(),updated_at=now(),
                result=jsonb_build_object('previous_attempt', jsonb_build_object(
                    'failure_code',failure_code,'finished_at',finished_at,'result',result)),
                failure_code=NULL,finished_at=NULL
                WHERE task_key=:key AND ((state IN ('pending','retry') AND next_attempt_at<=now())
                 OR (state='running' AND heartbeat_at<now()-interval '3 minutes')) RETURNING *"""),
                    dict(key=key),
                )
                .mappings()
                .first()
            )
        if job is None:
            return
        with self.active_lock:
            self.active_tasks[key] = job["fence"]
            self.current = key
        print(
            json.dumps(
                dict(event="task_started", kind=kind, subject=subject, attempt=job["attempts"])
            ),
            flush=True,
        )
        token = CURRENT_GUARD.set(inputs_current)
        timing = {"compute_lane_queue_seconds": 0.0, "workflow_queue_seconds": 0.0}
        timing_token = TASK_TIMINGS.set(timing)
        started = time.perf_counter()
        queue_seconds = max(0.0, (job["started_at"] - job["queued_at"]).total_seconds())
        try:
            with self.workflow_slot(compute, timing):
                require_current()
                result = operation(key)
                require_current()
            result = dict(
                result if isinstance(result, dict) else {"payload": result},
                execution=dict(
                    queue_seconds=queue_seconds,
                    operation_wall_seconds=time.perf_counter() - started,
                    compute_lane_queue_seconds=timing["compute_lane_queue_seconds"],
                    workflow_queue_seconds=timing["workflow_queue_seconds"],
                    publication_wait_seconds=timing.get("publication_wait_seconds", 0.0),
                    service_seconds=max(
                        0.0,
                        time.perf_counter()
                        - started
                        - timing["compute_lane_queue_seconds"]
                        - timing["workflow_queue_seconds"],
                    ),
                    code_identity=self.code_identity if compute else None,
                    simulation_mode="full_replay_with_shared_intermediates" if compute else None,
                ),
            )
            if completed_is_valid is not None and not completed_is_valid():
                raise ValueError("task_publication_verification_failed")
            result = json.dumps(result, default=str, ensure_ascii=False, allow_nan=False)
            if self.stop.is_set():
                raise RuntimeError("worker_lease_heartbeat_lost")
            with self.engine.begin() as c:
                c.execute(
                    text("""UPDATE ops.pipeline_task SET state='completed',finished_at=now(),
updated_at=now(),
                    result=CAST(:result AS jsonb),failure_code=NULL WHERE task_key=:key
AND fence=:fence"""),
                    dict(key=key, fence=job["fence"], result=result),
                )
            print(json.dumps(dict(event="task_completed", kind=kind, subject=subject)), flush=True)
        except Exception as error:
            # No URLs, SQL bind parameters, tracebacks or credentials in durable public diagnostics.
            code = type(error).__name__ + ":" + (str(error).splitlines() or [""])[0][:160]
            if any(x in code.lower() for x in ("://", "password", "[sql", "[parameters")):
                code = type(error).__name__
            import traceback

            trace = [
                dict(file=Path(f.filename).name, line=f.lineno, function=f.name)
                for f in traceback.extract_tb(error.__traceback__)[-12:]
            ]
            state = failure_state(kind, error)
            from style_rotation.data.references import VixAvailabilityPending

            waiting = (
                kind == "refresh" and subject == "vix" and isinstance(error, VixAvailabilityPending)
            )
            delay = retry_delay(job["attempts"])
            if waiting:
                delay = max(60, (error.retry_at - datetime.now(UTC)).total_seconds())
            with self.engine.begin() as c:
                c.execute(
                    text("""UPDATE ops.pipeline_task SET state=:state,updated_at=now(),
finished_at=now(),result=CAST(:result AS jsonb),failure_code=:code,
                    next_attempt_at=now()+make_interval(secs=>:delay),
queued_at=now()+make_interval(secs=>:delay) WHERE
task_key=:key AND fence=:fence"""),
                    dict(
                        key=key,
                        fence=job["fence"],
                        code=code,
                        delay=delay,
                        state=state,
                        result=json.dumps(
                            dict(
                                **(
                                    {
                                        "publication": error.publication,
                                        "waiting_for_availability": True,
                                        "retry_at": error.retry_at.isoformat(),
                                    }
                                    if waiting
                                    else {}
                                ),
                                execution=dict(
                                    queue_seconds=queue_seconds,
                                    operation_wall_seconds=time.perf_counter() - started,
                                    compute_lane_queue_seconds=timing["compute_lane_queue_seconds"],
                                    workflow_queue_seconds=timing["workflow_queue_seconds"],
                                    publication_wait_seconds=timing.get(
                                        "publication_wait_seconds", 0.0
                                    ),
                                    service_seconds=max(
                                        0.0,
                                        time.perf_counter()
                                        - started
                                        - timing["compute_lane_queue_seconds"]
                                        - timing["workflow_queue_seconds"],
                                    ),
                                    failure_class=state,
                                    exception_type=type(error).__name__,
                                    trace=trace,
                                ),
                            )
                        ),
                    ),
                )
            print(
                json.dumps(dict(event="task_" + state, kind=kind, subject=subject, reason=code)),
                flush=True,
            )
        finally:
            TASK_TIMINGS.reset(timing_token)
            CURRENT_GUARD.reset(token)
            with self.active_lock:
                self.active_tasks.pop(key, None)
                self.current = next(iter(self.active_tasks), None)

    def refresh(self, lane_key: Any, target: Any = None) -> Any:
        lane = PRODUCTION_LANES[cast(ProductionLane, lane_key)]
        target = target or expected_session(lane.market_key)
        code = refresh_lane(
            self.database_url, self.root, lane_key, target=target, recheck_current=True
        )
        if code:
            raise ValueError("upstream_or_quality_gate_not_current")
        pool = self.pools.resolve(
            profile="production_current",
            activation_channel=PRODUCTION_LANES[cast(ProductionLane, lane_key)].activation_channel,
        )
        if pool.coverage_end < target:
            raise ValueError("acquisition_returned_without_current_publication")
        if not self.acquisition_is_current(lane, target):
            raise ValueError("acquisition_publication_not_current")
        return dict(through=pool.coverage_end, revision=pool.asset_pool_revision_id)

    def acquisition_is_current(self, lane, target):
        # Member observation freshness has its own reconciliation task and UI field.
        # A delayed proxy must not reopen an already successful price capture.
        pool = self.pools.resolve(
            profile="production_current", activation_channel=lane.activation_channel
        )
        return pool.coverage_end >= target

    def vix_is_current(self, target):
        pool = self.pools.resolve(
            profile="production_current",
            activation_channel=PRODUCTION_LANES["us_stock_sp500"].activation_channel,
        )
        try:
            return pool.binding("implied_volatility").coverage_end >= target
        except LookupError:
            return False

    def cycle(
        self,
        *,
        lanes: Any = None,
        products: Any = None,
        acquire: Any = True,
        backtests: Any = True,
        recommendations: bool = True,
    ) -> None:
        selected = lanes or (
            "us_etf_exact20",
            "cn_etf_style9_plus_star1",
            "cn_etf_industry6",
            "us_stock_sp500",
        )
        for lane_key in selected:
            if self.stop.is_set():
                break
            from style_rotation.data.publication_readiness import publication
            from style_rotation.product.run_revision import candidate_inputs

            from style_rotation.runtime.maintenance_receipt import (
                MaintenanceReceipts, input_token, publication_state,
            )
            if not hasattr(self, "_maintenance_receipts"):
                self._maintenance_receipts = MaintenanceReceipts()
            token = input_token(self, lane_key, acquire)
            if self._maintenance_receipts.reusable(
                lane_key, token, publication_state(self.engine, lane_key),
                lambda: self.audit_lane_projections(lane_key),
            ):
                continue
            lane = PRODUCTION_LANES[cast(ProductionLane, lane_key)]
            pool = self.pools.resolve(
                profile="research_backtest", activation_channel=lane.research_source_channel
            )
            try:
                with publication(
                    self.engine,
                    lane_key,
                    {lane.activation_channel, lane.research_source_channel},
                    {str(state.security_sid) for state in pool.asset_states},
                ) as batch:
                    verified_token = self._maintain_lane(lane_key, acquire=acquire)
                    batch["references"] = candidate_inputs(self.engine, unified=True)
                self._maintenance_receipts.remember(
                    lane_key, verified_token, input_token(self, lane_key, acquire),
                    publication_state(self.engine, lane_key),
                )
            except LookupError as error:
                if str(error).startswith(
                    (
                        "data_publication_not_ready",
                        "signal_fact_projection_not_ready",
                        "asset_history_not_ready",
                    )
                ):
                    continue
                raise
        if recommendations:
            self.run_recommendations(lanes=selected, products=products)
        if backtests:
            self.run_backtests(lanes=selected, products=products)

    def _maintain_lane(self, lane_key, *, acquire):
        lane = PRODUCTION_LANES[cast(ProductionLane, lane_key)]
        target = expected_session(lane.market_key)
        if acquire:
            self.task(
                "refresh",
                lane_key,
                acquisition_fingerprint(lane_key, target, recheck_at=datetime.now(UTC)),
                lambda _key, lane_key=lane_key, target=target: self.refresh(lane_key, target),
                completed_is_valid=lambda lane=lane, target=target: self.acquisition_is_current(
                    lane, target
                ),
            )
        if acquire and lane_key == "us_stock_sp500":
            self.task(
                "refresh",
                "vix",
                str(target),
                lambda _key, target=target: refresh_vix(self.database_url, self.root, target),
                completed_is_valid=lambda target=target: self.vix_is_current(target),
            )
        pool = self.pools.resolve(
            profile="production_current", activation_channel=lane.activation_channel
        )
        from style_rotation.data.ingestion.research import admit_shared_assets

        self.task(
            "refresh",
            "shared_assets:" + lane_key,
            str(pool.asset_pool_revision_id) + ":canonical-history-v1",
            lambda _key, lane_key=lane_key: admit_shared_assets(self.engine, self.root, lane_key),
            completed_is_valid=lambda pool=pool: self.asset_admission_current(pool),
        )
        admission_key = sha256_hexdigest(
            dict(
                kind="refresh",
                subject="shared_assets:" + lane_key,
                input=str(pool.asset_pool_revision_id) + ":canonical-history-v1",
            )
        )
        with self.engine.connect() as c:
            admitted = c.scalar(
                text("SELECT state='completed' FROM ops.pipeline_task WHERE task_key=:k"),
                dict(k=admission_key),
            )
        if not admitted:
            raise LookupError("data_publication_not_ready:source_admission")
        if lane_key == "us_stock_sp500":
            from style_rotation.data.security_distribution import maintain_distributions
            maintain_distributions(self.engine, self.root / "asset-data")
            from style_rotation.data.ingestion.membership_head import (
                membership_consumers_current,
                reconcile_membership_consumers,
            )

            self.task(
                "membership",
                "sp500_canonical_head",
                str(pool.asset_pool_revision_id),
                lambda _key, lane=lane, pool=pool: reconcile_membership_consumers(
                    self.engine, self.pools, lane, pool.coverage_end
                ),
                completed_is_valid=lambda lane=lane, pool=pool: membership_consumers_current(
                    self.engine, self.pools, lane, pool.coverage_end
                ),
            )
        self.task(
            "research",
            lane_key,
            str(pool.asset_pool_revision_id),
            lambda _key, lane_key=lane_key: publish_research_tail(self.engine, self.root, lane_key),
            completed_is_valid=lambda lane=lane, pool=pool: self.shared_inputs_current(lane, pool),
        )
        if not self.shared_inputs_current(lane, pool):
            raise LookupError("data_publication_not_ready:shared_inputs")
        from style_rotation.runtime.maintenance_receipt import input_token
        verified_token = input_token(self, lane_key, acquire)
        self.prepare_lane(lane_key)
        return verified_token

    def audit_lane_projections(self, lane_key):
        from style_rotation.data.ready_market import all_ready
        refs = getattr(self, "_lane_ready_references", {}).get(lane_key)
        return refs is not None and all_ready(self._ready_assets, refs)

    def prepare_lane(self, lane_key):
        from pathlib import Path

        from style_rotation.data.ready_market import (
            all_ready,
            key_for,
            preparation_references,
            prepare_pending,
        )
        from style_rotation.data.unified import UnifiedAssetData
        from style_rotation.data.universe_identity import membership_universe

        if not hasattr(self, "_ready_assets"):
            self._ready_assets = UnifiedAssetData(
                self.engine, Path(self.root) / "asset-data", historical_assembly=True
            )
        lane = PRODUCTION_LANES[lane_key]
        pool = self.pools.resolve(
            profile="research_backtest", activation_channel=lane.research_source_channel
        )
        sids = {s.security_sid for s in pool.asset_states}
        if pool.membership_mode in DATED_MEMBERSHIP_MODES:
            ref = self._ready_assets.membership_reference(
                membership_universe(self._ready_assets, pool)
            )
            sids.update(
                i.security_sid for i in ref.timeline(start=ref.coverage_start, end=ref.coverage_end)
            )
        references = preparation_references(self._ready_assets, security_sids=sids)
        ready_fingerprint = sha256_hexdigest(tuple(key_for(r) for r in references))
        self.task(
            "refresh",
            "ready_market_v1:" + lane_key,
            ready_fingerprint,
            lambda _key: prepare_pending(self._ready_assets, references),
            completed_is_valid=lambda: all_ready(self._ready_assets, references),
        )

        if not all_ready(self._ready_assets, references):
            raise LookupError("data_publication_not_ready:market_projection")
        from style_rotation.product.run_revision import candidate_inputs
        from style_rotation.product.signal_inputs import (
            prepare_signal_inputs,
            signal_candidate_inputs,
        )

        for product in self.app.state.product_management.list():
            if (
                product.lifecycle_state == "active"
                and product.production_activation_channel == lane.activation_channel
            ):
                binding = self.app.state.product_recommendations._binding(product.product_key)
                self.task(
                    "refresh",
                    "signal_facts:" + product.product_key,
                    sha256_hexdigest(
                        dict(
                            ready=ready_fingerprint,
                            configuration=binding.configuration,
                            dependencies=candidate_inputs(
                                self.engine, unified=True, configuration=binding.configuration
                            ),
                            day=expected_session(lane.market_key),
                        )
                    ),
                    lambda _key, binding=binding: dict(
                        input_fingerprint=sha256_hexdigest(
                            prepare_signal_inputs(self.engine, binding.configuration)
                        )
                    ),
                )
                # A swallowed task exception is not evidence of prepared inputs.
                signal_candidate_inputs(self.engine, configuration=binding.configuration)
        self.wake_ready_dependents(lane_key, ready_fingerprint)
        if not hasattr(self, "_lane_ready_references"):
            self._lane_ready_references = {}
        self._lane_ready_references[lane_key] = references

    def wake_ready_dependents(self, lane_key, fingerprint):
        """Release only missing-history retries that predate this ready publication."""
        channel = PRODUCTION_LANES[lane_key].activation_channel
        products = [
            p.product_key
            for p in self.app.state.product_management.list()
            if p.lifecycle_state == "active" and p.production_activation_channel == channel
        ]
        if not products:
            return
        ready_key = sha256_hexdigest(
            dict(kind="refresh", subject="ready_market_v1:" + lane_key, input=fingerprint)
        )
        with self.engine.begin() as c:
            c.execute(
                text("""UPDATE ops.pipeline_task AS dependent SET
                next_attempt_at=now(),queued_at=now(),updated_at=now()
                FROM ops.pipeline_task AS ready
                WHERE ready.task_key=:ready_key AND ready.state='completed'
                AND dependent.kind IN ('recommend','backtest')
                AND dependent.subject=ANY(:products) AND dependent.state='retry'
                AND dependent.failure_code LIKE '%asset_history_not_ready%'
                AND dependent.finished_at<=ready.finished_at
                AND dependent.next_attempt_at>now()"""),
                dict(ready_key=ready_key, products=products),
            )

    def asset_admission_current(self, pool):
        required = {
            s.listing_sid for s in pool.asset_states if s.has_usable_market_data and s.is_tradable
        }
        from style_rotation.data.listing_identity import listing_aliases

        aliases = listing_aliases(self.engine)
        required = {aliases.get(s, s) for s in required}
        if not required:
            return False
        with self.engine.connect() as c:
            admitted = set(
                c.execute(
                    text(
                        "SELECT h.listing_sid FROM data.asset_dimension_head h "
                        "JOIN data.dataset_revision r USING(dataset_revision_id) "
                        "JOIN catalog.listing l USING(listing_sid) "
                        "JOIN data.asset_status_head a ON a.security_sid=l.security_sid "
                        "WHERE h.dimension_key='market_daily_bar' "
                        "AND h.listing_sid=ANY(CAST(:ids AS uuid[])) AND r.coverage_end>=:day"
                    ),
                    dict(ids=list(required), day=pool.coverage_end),
                ).scalars()
            )
        return admitted == required

    def shared_inputs_current(self, lane, source):
        from style_rotation.data.ingestion.compatibility_references import (
            pending_reference_replacements,
        )

        current = self.pools.resolve(
            profile="research_backtest", activation_channel=lane.research_source_channel
        )
        from style_rotation.data.listing_identity import listing_aliases

        aliases = listing_aliases(self.engine)
        from style_rotation.data.ingestion.fixed_membership import fixed_membership_current

        if not fixed_membership_current(self.engine, current):
            return False
        if any(s.listing_sid in aliases for s in current.asset_states):
            return False
        return current.coverage_end >= source.coverage_end and not pending_reference_replacements(
            self.engine, current, source
        )

    def run_membership(self, *, lanes=None, products=None):
        if lanes and "us_stock_sp500" not in lanes:
            return
        from datetime import UTC, datetime

        from style_rotation.data.ingestion.membership_monitor import monitor_window, scan_membership

        pool = self.pools.resolve(
            profile="research_backtest", activation_channel="research_us_stock_sp500_historical"
        )
        today = datetime.now(UTC).date()
        start, end = monitor_window(pool.coverage_end, today)
        self.task(
            "membership",
            "sp500_official",
            sha256_hexdigest(dict(bucket=int(datetime.now(UTC).timestamp()) // 21600, policy=4)),
            lambda _key: scan_membership(
                self.engine, pool.universe_definition_id, start, end, stop=self.stop
            ),
        )

    def run_recommendations(self, *, lanes=None, products=None):
        selected = lanes or tuple(PRODUCTION_LANES)
        # Every strategy dependency is fingerprinted. A cross-market input change invalidates work.
        with self.engine.connect() as c:
            heads = [
                tuple(str(v) for v in row)
                for row in c.execute(
                    text(
                        "SELECT usage_profile,activation_channel,asset_pool_revision_id FROM "
                        "data.asset_pool_head ORDER BY 1,2"
                    )
                )
            ]
        unified = (
            getattr(getattr(self.app.state, "framework_sessions", None), "unified_inputs", False)
            is True
        )
        if unified:
            from style_rotation.product.run_revision import candidate_inputs
            from style_rotation.product.signal_inputs import signal_candidate_inputs

            snapshot = candidate_inputs(self.engine, unified=True)
            scope_cache = {}
            heads_fp = sha256_hexdigest(snapshot)
        else:
            heads_fp = sha256_hexdigest(heads)
        from style_rotation.product.validity import record_invalidations

        record_invalidations(self.engine)
        recommendations = self.app.state.product_recommendations
        for product in self.app.state.product_management.list():
            if product.lifecycle_state != "active" or (
                products and product.product_key not in products
            ):
                continue
            if product.production_activation_channel not in {
                PRODUCTION_LANES[cast(ProductionLane, k)].activation_channel for k in selected
            }:
                continue
            binding = recommendations._binding(product.product_key)
            if "framework_selection" not in binding.configuration:
                continue
            if unified:
                try:
                    heads_fp = sha256_hexdigest(
                        signal_candidate_inputs(
                            self.engine,
                            unified=True,
                            configuration=binding.configuration,
                            snapshot=snapshot,
                            scope_cache=scope_cache,
                        )
                    )
                except LookupError as error:
                    if (
                        not str(error).startswith("data_publication_not_ready")
                        and str(error) not in {"signal_fact_projection_not_ready"}
                        and not str(error).startswith("asset_history_not_ready")
                    ):
                        raise
                    continue  # maintenance owns preparation; no bogus product failure
            selection = binding.configuration.get("framework_selection")
            if selection is None:
                continue
            from style_rotation.experiment.framework_session import FrameworkDraft

            draft = FrameworkDraft(
                selection=selection,
                maximum_signal_age_days=binding.configuration.get("maximum_signal_age_days", 10),
            )
            lane = next(
                v
                for v in PRODUCTION_LANES.values()
                if v.activation_channel == product.production_activation_channel
            )
            due = latest_due(
                lane.market_key,
                [b.frequencies[0] for b in draft.selection.branches],
                expected_session(lane.market_key),
            )
            fingerprint = sha256_hexdigest(
                dict(
                    heads=heads_fp,
                    version=binding.product_version_id,
                    due=due,
                    recommendation_policy=3 if unified else 2,
                )
            )

            def recommend(
                _key: Any, product: Any = product, binding: Any = binding, due: Any = due
            ) -> Any:
                available = self.pools.resolve(
                    profile="production_current",
                    activation_channel=product.production_activation_channel,
                )
                if available.coverage_end < due:
                    raise ValueError("recommendation_waiting_for_latest_due_data")
                result = recommendations.run_due(
                    product.product_key, expected_product_version_id=binding.product_version_id
                )
                if result.status != "completed":
                    raise ValueError(result.failure_code or "recommendation_failed")
                if result.decision_session < due:
                    raise ValueError("recommendation_waiting_for_latest_due_data")
                return asdict(result)

            self.task(
                "recommend",
                product.product_key,
                fingerprint,
                recommend,
                inputs_current=(
                    lambda binding=binding, expected=heads_fp: self.binding_is_current(
                        binding, expected, signal=True
                    )
                )
                if unified
                else None,
                completed_is_valid=lambda binding=binding, due=due: (
                    self.recommendation_is_current(binding, due) if unified else True
                ),
            )

    def run_backtests(self, *, lanes=None, products=None):
        selected = lanes or tuple(PRODUCTION_LANES)
        with self.engine.connect() as c:
            heads = [
                tuple(str(v) for v in row)
                for row in c.execute(
                    text(
                        "SELECT usage_profile,activation_channel,asset_pool_revision_id "
                        "FROM data.asset_pool_head ORDER BY 1,2"
                    )
                )
            ]
        unified = (
            getattr(getattr(self.app.state, "framework_sessions", None), "unified_inputs", False)
            is True
        )
        if unified:
            from style_rotation.product.run_revision import candidate_inputs

            snapshot = candidate_inputs(self.engine, unified=True)
            scope_cache = {}
            heads_fp = sha256_hexdigest(snapshot)
        else:
            heads_fp = sha256_hexdigest(heads)
        from style_rotation.product.validity import record_invalidations

        record_invalidations(self.engine)
        recommendations = self.app.state.product_recommendations
        for product in self.app.state.product_management.list():
            if product.lifecycle_state not in {"active", "invalidated"} or (
                products and product.product_key not in products
            ):
                continue
            if product.production_activation_channel not in {
                PRODUCTION_LANES[cast(ProductionLane, k)].activation_channel for k in selected
            }:
                continue
            binding = recommendations._binding(product.product_key)
            if "framework_selection" not in binding.configuration:
                continue
            if unified:
                try:
                    heads_fp = sha256_hexdigest(
                        candidate_inputs(
                            self.engine,
                            unified=True,
                            configuration=binding.configuration,
                            snapshot=snapshot,
                            scope_cache=scope_cache,
                        )
                    )
                except LookupError as error:
                    if str(error).startswith("data_publication_not_ready"):
                        continue
                    raise
            if "framework_selection" not in binding.configuration:
                continue
            fingerprint = sha256_hexdigest(
                dict(
                    heads=heads_fp,
                    version=binding.product_version_id,
                    evidence_schema=7 if unified else 4,
                )
            )
            # Invalid evidence is handled by the durable repair task below.
            with suppress(LookupError, ValueError, OSError):
                self.prepare_backtest_summary(binding, fingerprint)
            if self.backtest_is_current(binding, fingerprint):
                continue
            # A repair gets its own task/row; retain the prior immutable result locator.
            with self.engine.connect() as c:
                prior_task = c.scalar(
                    text(
                        "SELECT task_key FROM product.rolling_backtest WHERE product_version_id=:v "
                        "AND input_fingerprint=:fp ORDER BY created_at DESC LIMIT 1"
                    ),
                    dict(v=binding.product_version_id, fp=fingerprint),
                )
            scheduled_fingerprint = (
                sha256_hexdigest(dict(inputs=fingerprint, repairs=prior_task))
                if prior_task
                else fingerprint
            )
            self.task(
                "backtest",
                product.product_key,
                scheduled_fingerprint,
                lambda key, binding=binding, fingerprint=fingerprint: self.backtest(
                    key, binding, fingerprint
                ),
                inputs_current=(
                    lambda binding=binding, expected=heads_fp: self.binding_is_current(
                        binding, expected
                    )
                )
                if unified
                else None,
                completed_is_valid=lambda binding=binding, fingerprint=fingerprint: (
                    self.backtest_is_current(binding, fingerprint)
                ),
            )

    def binding_is_current(self, binding, expected, *, signal=False):
        if self.stop.is_set():
            raise RuntimeError("worker_stopped")
        current = self.app.state.product_recommendations._binding(binding.product_key)
        if current.product_version_id != binding.product_version_id:
            return False
        from style_rotation.product.run_revision import candidate_inputs

        if signal:
            from style_rotation.product.signal_inputs import (
                signal_candidate_inputs as candidate_inputs,
            )
        from style_rotation.data.publication_readiness import PublicationNotReady

        scope_cache = {}
        while not self.stop.is_set():
            try:
                return expected == sha256_hexdigest(
                    candidate_inputs(self.engine, unified=True, configuration=binding.configuration,
                                     scope_cache=scope_cache)
                )
            except PublicationNotReady:
                from style_rotation.runtime.task_policy import TASK_TIMINGS

                started = time.perf_counter()
                self.stop.wait(1)
                timing = TASK_TIMINGS.get()
                if timing is not None:
                    timing["publication_wait_seconds"] = (
                        timing.get("publication_wait_seconds", 0.0) + time.perf_counter() - started
                    )
        raise RuntimeError("worker_stopped")

    def recommendation_is_current(self, binding, due):
        from style_rotation.product.signal_inputs import signal_candidate_inputs as candidate_inputs

        with self.engine.connect() as c:
            row = (
                c.execute(
                    text(
                        "SELECT r.input_document,r.decision_sess"
                        "ion FROM product.recommendation_head h "
                        "JOIN ops.product_run r ON r.product_recom"
                        "mendation_id=h.product_recommendation_id "
                        "WHERE h.product_version_id=:v AND r.status='c"
                        "ompleted' ORDER BY r.finished_at DESC LIMIT 1"
                    ),
                    dict(v=binding.product_version_id),
                )
                .mappings()
                .first()
            )
        return bool(
            row
            and row["decision_session"] >= due
            and row["input_document"]
            and sha256_hexdigest(row["input_document"].get("catalog"))
            == sha256_hexdigest(
                candidate_inputs(self.engine, unified=True, configuration=binding.configuration)
            )
        )

    def _rolling_record(self, binding, fingerprint):
        with self.engine.connect() as c:
            return (
                c.execute(
                    text(
                        "SELECT object_path,content_hash FROM product.rolling_backtest "
                        "WHERE product_version_id=:v AND input_fingerprint=:fp "
                        "ORDER BY created_at DESC LIMIT 1"
                    ),
                    dict(v=binding.product_version_id, fp=fingerprint),
                )
                .mappings()
                .first()
            )

    def prepare_backtest_summary(self, binding, fingerprint):
        """Explicit maintenance-only legacy adapter; never called by an HTTP reader."""
        from pathlib import Path

        from style_rotation.runtime.rolling_artifact import adapt_legacy

        row = self._rolling_record(binding, fingerprint)
        if row is not None:
            path = Path(row["object_path"]).resolve()
            if not path.is_relative_to((self.root / "rolling-backtests").resolve()):
                raise ValueError("rolling_evidence_path_invalid")
            adapt_legacy(path, row["content_hash"])

    def backtest_is_current(self, binding, fingerprint):
        from pathlib import Path

        from style_rotation.runtime.rolling_artifact import read_summary

        row = self._rolling_record(binding, fingerprint)
        if row is None:
            return False
        path = Path(row["object_path"]).resolve()
        if not path.is_relative_to((self.root / "rolling-backtests").resolve()):
            return False
        try:
            summary = read_summary(path, row["content_hash"])
            return summary["metadata"]["input_fingerprint"] == fingerprint and summary["metadata"][
                "product_version_id"
            ] == str(binding.product_version_id)
        except (ValueError, LookupError, OSError):
            return False

    def backtest(self, key: Any, binding: Any, fingerprint: Any) -> Any:
        from style_rotation.experiment.framework_session import FrameworkDraft, FrameworkSubmit

        sessions = self.app.state.framework_sessions
        actor = WORKER_KEY
        draft = FrameworkDraft(
            selection=research_selection(binding.configuration["framework_selection"]),
            maximum_signal_age_days=binding.configuration.get("maximum_signal_age_days", 10),
        )
        investment = draft.selection.investment
        lane = next(
            v
            for v in PRODUCTION_LANES.values()
            if v.research_source_channel == investment.activation_channel
        )
        required_end = expected_session(lane.market_key)

        def require_envelope():
            from style_rotation.runtime.task_policy import require_current

            require_current()
            if getattr(sessions, "unified_inputs", False) is not True:
                return
            from style_rotation.product.run_revision import candidate_inputs

            actual = sha256_hexdigest(
                dict(
                    heads=sha256_hexdigest(
                        candidate_inputs(
                            self.engine, unified=True, configuration=binding.configuration
                        )
                    ),
                    version=binding.product_version_id,
                    evidence_schema=7,
                )
            )
            if actual != fingerprint:
                raise ValueError("backtest_inputs_changed_requeue")

        require_envelope()
        if getattr(sessions, "unified_inputs", False) is True:
            from style_rotation.product.validity import compile_product_maintenance

            compiled = compile_product_maintenance(
                sessions, self.engine, binding, draft, actor=actor
            )
        else:
            compiled = sessions.compile(draft, actor=actor)
        try:
            require_envelope()
            task = sessions.submit(
                FrameworkSubmit(compiled_id=compiled.compiled_id, submission_key=uuid.uuid4()),
                actor=actor,
            )
        except Exception:
            sessions.release_compilation(compiled.compiled_id, actor=actor)
            raise
        try:
            last_guard = time.perf_counter()
            while task.status in {"queued", "running"}:
                if time.perf_counter() - last_guard >= 30:
                    try:
                        require_envelope()
                    except Exception:
                        task = sessions.cancel(task.task_id, actor=actor)
                        raise
                    last_guard = time.perf_counter()
                if self.stop.wait(1):
                    task = sessions.cancel(task.task_id, actor=actor)
                    raise RuntimeError("worker_stopped_during_backtest")
                task = sessions.get(task.task_id, actor=actor)
            if task.status != "completed":
                detail = sessions.task_detail(task.task_id, actor=actor)
                reasons = "; ".join(str(f["summary"]) for f in detail.branch_failures)
                raise ValueError(
                    "rolling_backtest_" + task.status + ":" + (reasons or str(task.error))
                )
            result = sessions.result(task.task_id, actor=actor)
            require_envelope()
            document = dict(
                compiled_input_fingerprint=compiled.fingerprint,
                computation_input_fingerprint=result.input_fingerprint
                if hasattr(result, "input_fingerprint")
                else compiled.fingerprint,
                product_key=binding.product_key,
                product_version_id=str(binding.product_version_id),
                input_fingerprint=fingerprint,
                start=str(compiled.start),
                end=str(compiled.end),
                expected_market_session=str(required_end),
                market_current=compiled.end >= required_end,
            )
            from style_rotation.runtime.rolling_artifact import publish

            provenance = sessions.common_evidence(task.task_id, actor=actor) if result.paths else {}
            paths = (
                {
                    **sessions.evidence(
                        task.task_id, p.result_id, actor=actor, include_provenance=False
                    ).model_dump(mode="json"),
                    "cost_profile": p.cost_profile,
                }
                for p in result.paths
            )
            path, digest = publish(self.root / "rolling-backtests", document, paths, provenance)
            require_envelope()
            with self.engine.begin() as c:
                c.execute(
                    text("""INSERT INTO product.rolling_backtest
(task_key,product_key,product_version_id,input_fingerprint,coverage_start,coverage_end,object_path,content_hash)
                    VALUES (:key,:product,:version,:fp,:start,:end,:path,:hash) ON
CONFLICT DO NOTHING"""),
                    dict(
                        key=key,
                        product=binding.product_key,
                        version=binding.product_version_id,
                        fp=fingerprint,
                        start=compiled.start,
                        end=compiled.end,
                        path=str(path),
                        hash=digest,
                    ),
                )
            return dict(start=compiled.start, end=compiled.end, evidence_sha256=digest)
        finally:
            if task.status not in {"queued", "running"}:
                sessions.release(task.task_id, actor=actor)

    def run(self, *, once: Any = False, **options: Any) -> None:
        with self.engine.connect() as lease:
            if not lease.scalar(text("SELECT pg_try_advisory_lock(:lock)"), dict(lock=LOCK_ID)):
                raise RuntimeError("another_pipeline_worker_is_running")
            # The global lease proves the previous owner is gone; release all its
            # interrupted jobs, including those superseded by a new input fingerprint.
            with self.engine.begin() as c:
                c.execute(
                    text(
                        "UPDATE ops.pipeline_task SET state='retry',fence=fence+1,"
                        "next_attempt_at=now(),updated_at=now(),fa"
                        "ilure_code='previous_worker_interrupted' "
                        "WHERE state='running'"
                    )
                )
                # The former global preparation task is replaced by per-lane tasks.
                # Retain its audit row, but do not display abandoned retry work forever.
                c.execute(
                    text(
                        "UPDATE ops.pipeline_task SET state='superseded',fence=fence+1,"
                        "finished_at=now(),updated_at=now(),"
                        "failure_code='ready_preparation_scoped_by_lane' "
                        "WHERE kind='refresh' AND subject='ready_market_v1' "
                        "AND state IN ('pending','retry','blocked')"
                    )
                )
            beat = threading.Thread(target=self.heartbeat, daemon=True)
            beat.start()
            try:
                if once:
                    self.cycle(**options)
                    return
                self._continuous_cycles(options)
            finally:
                self.stop.set()
                beat.join(timeout=35)
                lease.execute(text("SELECT pg_advisory_unlock(:lock)"), dict(lock=LOCK_ID))

    def _continuous_cycles(self, options):
        # Keep acquisition/retry independent of both model workloads. At most one
        # recommendation batch and one backtest batch can exist, including queued work.
        operations = {
            "maintenance": lambda **_: self.cycle(
                **{**options, "backtests": False, "recommendations": False}
            )
        }
        if options.get("recommendations", True):
            operations["recommendation"] = self.run_recommendations
        if options.get("backtests", True):
            operations["backtest"] = self.run_backtests
        if options.get("acquire", True):
            operations["membership"] = self.run_membership
        pending = {}
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="pipeline-compute") as executor:
            while not self.stop.is_set():
                for kind, operation in operations.items():
                    future = pending.get(kind)
                    if future is not None and not future.done():
                        continue
                    if future is not None:
                        try:
                            future.result()
                        except Exception as error:
                            print(
                                json.dumps(
                                    dict(
                                        event=f"{kind}_cycle_retry", error_type=type(error).__name__
                                    )
                                ),
                                flush=True,
                            )
                    if not self.stop.is_set():
                        pending[kind] = executor.submit(
                            operation, lanes=options.get("lanes"), products=options.get("products")
                        )
                self.stop.wait(60)


def research_selection(document: Any) -> Any:
    """Compatibility name; products and experiments now resolve the same full bundle."""
    from style_rotation.data.consumer_channels import canonical_selection

    return canonical_selection(document)
