"""Signal-period facts, separate from the rolling valuation input envelope.

Only reads published data. Small immutable hashes are cached; no acquisition,
cleaning, database maintenance, or fallback to superseded facts happens here.
"""

import hashlib
import json
from contextvars import ContextVar
from dataclasses import asdict
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from uuid import UUID

import pandas as pd
from sqlalchemy import text

from style_rotation.core.canonical import sha256_hexdigest

_PREPARE = ContextVar("signal_fact_maintenance", default=False)
_BATCH = ContextVar("signal_fact_batch", default=None)

ROOT = Path("C:/ProgramData/MigratoryBird/v030/asset-data")
PROVENANCE = {"source_row_fingerprint", "source_as_of_at", "source_dataset_revision_id"}


def frame_facts(frame, through):
    frame = frame.copy()
    axes = [c for c in ("session_date", "observation_date", "effective_date") if c in frame]
    if not axes:
        raise ValueError("signal_fact_time_axis_missing")
    axis = axes[0]
    frame = frame.loc[pd.to_datetime(frame[axis]).dt.date <= through]
    columns = sorted(set(frame) - PROVENANCE)
    # Exact canonical values: do not use rounding to conceal historical revisions.
    sort = [c for c in ("listing_sid", "security_sid", "calendar_key", axis) if c in columns]
    frame = frame[columns].sort_values(sort).reset_index(drop=True)
    for column in columns:
        if frame[column].dtype == object:
            frame[column] = frame[column].map(
                lambda x: (
                    json.dumps(x, sort_keys=True, default=str)
                    if isinstance(x, (dict, list, tuple))
                    else x
                )
            )
    digest = hashlib.sha256(
        pd.util.hash_pandas_object(frame, index=False).values.tobytes()
    ).hexdigest()
    return dict(columns=columns, rows=len(frame), digest=digest)


@lru_cache(maxsize=8192)
def _price(engine, listing, revision, through):
    def compute():
        from style_rotation.data.unified import UnifiedAssetData

        assets = UnifiedAssetData(engine, ROOT)
        ref = assets.reference(UUID(listing), "market_daily_bar", revision_id=UUID(revision))
        return frame_facts(assets.read(ref, end=through), through)

    return projected_facts(engine, "asset_price", (listing, revision), through, compute)


@lru_cache(maxsize=2048)
def _reference(engine, revision, fingerprint_json, through):
    fingerprint = json.loads(fingerprint_json)

    def compute():
        from style_rotation.config.current_release import current_contract_component_sha256
        from style_rotation.data.revision.reader import DatasetReadRequest, DatasetRevisionReader

        reader = DatasetRevisionReader(
            engine, data_contract_sha256=current_contract_component_sha256("data_contracts")
        )
        frame = reader.read(
            dataset_revision_id=UUID(str(revision)),
            revision_fingerprint=fingerprint,
            data_root=ROOT,
            request=DatasetReadRequest(end=through),
        ).frame
        return frame_facts(frame, through)

    return projected_facts(engine, "reference", (revision, fingerprint), through, compute)


@lru_cache(maxsize=4096)
def _status(engine, security, revision, through):
    from style_rotation.data.asset_status import AssetStatusRepository

    def compute():
        ref = AssetStatusRepository(engine).reference(UUID(security), revision_id=UUID(revision))
        stop = through + timedelta(days=1)
        return tuple(
            dict(asdict(i), effective_to=min(i.effective_to, stop))
            for i in ref.intervals
            if i.effective_from < stop
        )

    return projected_facts(engine, "status", (security, revision), through, compute)


@lru_cache(maxsize=256)
def _members(engine, universe, revision, through):
    from style_rotation.data.membership_history import pin_membership

    def compute():
        ref = pin_membership(engine, UUID(universe), revision_id=UUID(revision))
        end = min(through, ref.coverage_end)
        return dict(through=end, intervals=ref.timeline(start=ref.coverage_start, end=end))

    return projected_facts(engine, "members", (universe, revision), through, compute)


def projection_identity(kind, source, through):
    from style_rotation.core.canonical import canonicalize

    return canonicalize(
        dict(policy="signal_fact_prefix.v1", kind=kind, source=source, through=through)
    )


def load_projection_batch(engine, doc, through):
    requests = [("asset_price", (sid, rid)) for sid, _, rid in doc["prices"]]
    requests += [("status", (sid, rid)) for sid, rid in doc["status"]]
    requests += [("members", (sid, rid)) for sid, rid in doc["members"]]
    requests += [
        ("reference", (b["dataset_revision_id"]["$uuid"], b["revision_fingerprint"]))
        for d in doc.get("compatibility", [])
        for b in d["bindings"]
    ]
    if not requests:
        return {}
    keys = [sha256_hexdigest(projection_identity(k, source, through)) for k, source in requests]
    with engine.connect() as c:
        rows = (
            c.execute(
                text(
                    "SELECT projection_key,input_document,facts,facts_hash "
                    "FROM data.signal_fact_projection WHERE "
                    "projection_key=ANY(CAST(:keys AS text[]))"
                ),
                dict(keys=keys),
            )
            .mappings()
            .all()
        )
    return {r["projection_key"]: r for r in rows}


@lru_cache(maxsize=1)
def signal_code_identity():
    from style_rotation.runtime.task_policy import computation_code_identity

    return computation_code_identity()


def projected_facts(engine, kind, source, through, compute):
    from style_rotation.core.canonical import canonicalize

    identity = projection_identity(kind, source, through)
    key = sha256_hexdigest(identity)
    batch = _BATCH.get()
    if batch is not None:
        row = batch.get(key)
    else:
        with engine.connect() as c:
            row = (
                c.execute(
                    text(
                        "SELECT input_document,facts,facts_hash "
                        "FROM data.signal_fact_projection WHERE projection_key=:key"
                    ),
                    dict(key=key),
                )
                .mappings()
                .first()
            )
    if row is not None:
        if row["input_document"] != identity or sha256_hexdigest(row["facts"]) != row["facts_hash"]:
            raise ValueError("signal_fact_projection_corrupt")
        return row["facts"]
    if not _PREPARE.get():
        raise LookupError("signal_fact_projection_not_ready")
    facts = canonicalize(compute())
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO "
                "data.signal_fact_projection(projection_key,input_document,facts,facts_hash)"
                " "
                "VALUES(:key,CAST(:doc AS jsonb),CAST(:facts AS jsonb),:hash) ON "
                "CONFLICT DO NOTHING"
            ),
            dict(
                key=key,
                doc=json.dumps(identity),
                facts=json.dumps(facts),
                hash=sha256_hexdigest(facts),
            ),
        )
    return facts


def prepare_signal_inputs(engine, configuration):
    token = _PREPARE.set(True)
    try:
        return signal_candidate_inputs(engine, configuration=configuration)
    finally:
        _PREPARE.reset(token)


def signal_day(configuration):
    from style_rotation.data.production import PRODUCTION_LANES
    from style_rotation.experiment.framework_session import FrameworkDraft
    from style_rotation.runtime.continuous import expected_session
    from style_rotation.runtime.pipeline_worker import latest_due

    selection = FrameworkDraft(selection=configuration["framework_selection"]).selection
    channel = selection.investment.activation_channel
    lane = next(
        v
        for v in PRODUCTION_LANES.values()
        if channel in (v.activation_channel, v.research_source_channel)
    )
    return latest_due(
        lane.market_key,
        [b.frequencies[0] for b in selection.branches],
        expected_session(lane.market_key),
    )


def signal_candidate_inputs(
    engine, *, unified=True, configuration, snapshot=None, scope_cache=None, through=None
):
    from style_rotation.product.run_revision import candidate_inputs

    doc = candidate_inputs(
        engine,
        unified=unified,
        configuration=configuration,
        snapshot=snapshot,
        scope_cache=scope_cache,
    )
    if not unified:
        return doc
    through = through or signal_day(configuration)
    token = _BATCH.set(load_projection_batch(engine, doc, through))
    try:
        return project_document(
            engine,
            doc,
            through,
            row_availability=(
                configuration.get("framework_selection", {}).get("schema_version")
                == "v0.26.framework_experiment.v1"
            ),
        )
    finally:
        _BATCH.reset(token)


def project_document(engine, doc, through, *, row_availability=False):
    doc["policy"] = "signal_period_facts.v1"
    doc["signal_through"] = str(through)
    doc["computation_code"] = signal_code_identity()
    doc["prices"] = [
        (listing, dimension, _price(engine, listing, revision, through))
        for listing, dimension, revision in doc["prices"]
    ]
    doc["status"] = [(sid, _status(engine, sid, rid, through)) for sid, rid in doc["status"]]
    doc["members"] = [(uid, _members(engine, uid, rid, through)) for uid, rid in doc["members"]]
    for dependency in doc.get("compatibility", []):
        # Owned framework factors use maximum_definition_availability and the
        # aligned model path: per-row times and decision cutoffs, not pool time.
        # Older adapters retain their causal fallback as an invalidation input.
        if row_availability:
            dependency.pop("knowledge_cutoff_at", None)
        bindings = []
        for binding in dependency["bindings"]:
            bindings.append(
                dict(
                    role=binding["dataset_role"],
                    category=binding["data_category"],
                    facts=_reference(
                        engine,
                        binding["dataset_revision_id"]["$uuid"],
                        json.dumps(binding["revision_fingerprint"], sort_keys=True),
                        through,
                    ),
                )
            )
        dependency["bindings"] = bindings
    return doc


def reusable_signal_run(engine, version, inputs):
    with engine.connect() as c:
        row = (
            c.execute(
                text(
                    "SELECT r.product_run_id,r.input_document FROM product.recommendation_head h "
                    "JOIN ops.product_run r ON "
                    "r.product_recommendation_id=h.product_recommendation_id "
                    "WHERE h.product_version_id=:v AND r.status='completed' ORDER BY "
                    "r.finished_at DESC LIMIT 1"
                ),
                dict(v=version),
            )
            .mappings()
            .first()
        )
    return (
        row["product_run_id"]
        if row
        and sha256_hexdigest((row["input_document"] or {}).get("catalog"))
        == sha256_hexdigest(inputs)
        else None
    )
