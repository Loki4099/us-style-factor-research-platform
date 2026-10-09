"""Do not turn an unchanged maintenance scan into a new publication window."""
from dataclasses import dataclass
from datetime import UTC, datetime
import time
from sqlalchemy import text
from style_rotation.core.canonical import sha256_hexdigest


def input_token(worker, lane_key, acquire):
    from style_rotation.runtime.pipeline_worker import acquisition_fingerprint
    from style_rotation.runtime.continuous import expected_session
    from style_rotation.data.production import PRODUCTION_LANES
    from style_rotation.product.run_revision import candidate_inputs
    now = datetime.now(UTC)
    target = expected_session(PRODUCTION_LANES[lane_key].market_key)
    facts = candidate_inputs(worker.engine, unified=True)
    # Conservative metadata envelope: no price payload reads, raw observations,
    # compute tasks, or publication fences. Unrelated metadata can cause one extra
    # maintenance pass, but a no-op publication cannot invalidate another receipt.
    metadata = {}
    with worker.engine.connect().execution_options(isolation_level="REPEATABLE READ") as c, c.begin():
        for table in (
            "catalog.security", "catalog.listing", "catalog.identifier_interval",
            "catalog.security_identity_resolution", "catalog.listing_identity_resolution",
            "catalog.listing_transition", "catalog.universe_definition",
            "catalog.security_lifecycle_event", "data.reviewed_lifecycle_head",
            "product.deployment", "product.product_version",
        ):
            metadata[table] = list(c.execute(text(
                "SELECT to_jsonb(t) FROM " + table + " t ORDER BY to_jsonb(t)::text"
            )).scalars())
        metadata["pending_maintenance"] = [tuple(r) for r in c.execute(text(
            "SELECT task_key,state,next_attempt_at,next_attempt_at<=now() "
            "FROM ops.pipeline_task WHERE kind NOT IN ('recommend','backtest') "
            "AND state IN ('pending','retry','blocked') ORDER BY task_key"
        ))]
    return sha256_hexdigest(dict(facts=dict(facts), metadata=metadata,
        code=worker.code_identity, lane=lane_key, acquire=acquire, target=target,
        today=now.date(), acquisition=acquisition_fingerprint(lane_key,target,recheck_at=now)))


def publication_state(engine, lane):
    with engine.connect() as c:
        row=c.execute(text("SELECT state,fence FROM ops.data_publication_batch WHERE scope_key=:lane"),
                      dict(lane=lane)).mappings().first()
    return dict(row) if row else None


@dataclass
class Receipt:
    token: str
    fence: int
    audited_at: float


class MaintenanceReceipts:
    def __init__(self, *, audit_seconds=300, clock=time.monotonic):
        self.values = {}
        self.audit_seconds = audit_seconds
        self.clock = clock

    def remember(self, lane, before, after, state):
        self.values.pop(lane, None)
        if before is not None and before == after and state and state["state"] == "ready":
            self.values[lane] = Receipt(after, state["fence"], self.clock())

    def reusable(self, lane, token, state, audit):
        saved=self.values.get(lane)
        if not saved or saved.token != token or not state or state["state"] != "ready" or state["fence"] != saved.fence:
            return False
        if self.clock()-saved.audited_at >= self.audit_seconds:
            try:
                valid=audit()
            except (LookupError, ValueError, OSError):
                valid=False
            if not valid:
                self.values.pop(lane,None)
                return False
            saved.audited_at=self.clock()
        return True
