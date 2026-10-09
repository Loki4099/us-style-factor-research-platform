"""Reviewed spin-off rights; a provider adjustment ratio is never a share entitlement.

A revision binds issuer terms and exact ex-date child valuation evidence. Only
maintenance may publish it. Consumers use the immutable reference in their input.
"""
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, NAMESPACE_URL, uuid5
import json

import numpy as np
import pandas as pd
from sqlalchemy import text
from style_rotation.core.canonical import canonicalize, sha256_hexdigest

POLICY = "security_distribution.v1"


@dataclass(frozen=True)
class SecurityDistribution:
    revision_id: UUID
    event_key: str
    parent_security_sid: UUID
    child_security_sid: UUID
    effective_session: date
    receipt_session: date
    executable_from: date
    shares_per_parent: Decimal
    currency: str
    known_at: datetime
    source_snapshot_id: UUID
    source_fingerprint: str
    child_open: Decimal
    child_close: Decimal
    child_price_revision_id: UUID
    child_price_fingerprint: str
    child_price_known_at: datetime
    provider_adjustment_ratio: Decimal | None = None
    completion_snapshot_id: UUID | None = None
    completion_fingerprint: str | None = None

    def __post_init__(self):
        if self.parent_security_sid == self.child_security_sid or not self.event_key:
            raise ValueError("distribution_identity_invalid")
        if not self.effective_session <= self.receipt_session <= self.executable_from:
            raise ValueError("distribution_execution_precedes_entitlement_or_receipt")
        for value in (self.shares_per_parent, self.child_open, self.child_close):
            if not value.is_finite() or value <= 0:
                raise ValueError("distribution_ratio_or_valuation_invalid")
        if self.provider_adjustment_ratio is not None and (
            not self.provider_adjustment_ratio.is_finite() or self.provider_adjustment_ratio <= 0
        ):
            raise ValueError("distribution_provider_adjustment_invalid")
        if any(t.utcoffset() is None for t in (self.known_at, self.child_price_known_at)):
            raise ValueError("distribution_knowledge_time_naive")
        if any(len(v) != 64 for v in (self.source_fingerprint, self.child_price_fingerprint)):
            raise ValueError("distribution_evidence_invalid")

    @property
    def fingerprint(self):
        return sha256_hexdigest(asdict(self))


def decode(document):
    d = dict(document)
    for key in ("revision_id", "parent_security_sid", "child_security_sid", "source_snapshot_id",
                "child_price_revision_id"):
        d[key] = UUID(d[key])
    if d.get("completion_snapshot_id") is not None:
        d["completion_snapshot_id"] = UUID(d["completion_snapshot_id"])
    for key in ("effective_session", "receipt_session", "executable_from"):
        d[key] = date.fromisoformat(d[key])
    for key in ("known_at", "child_price_known_at"):
        d[key] = datetime.fromisoformat(d[key].replace("Z", "+00:00"))
    for key in ("shares_per_parent", "child_open", "child_close", "provider_adjustment_ratio"):
        if d.get(key) is not None:
            d[key] = Decimal(str(d[key]))
    return SecurityDistribution(**d)


def pin_distributions(connection, security_sids, *, known_at, through):
    ids = list(security_sids)
    if not ids:
        return {}
    rows = connection.execute(text("""
        SELECT r.* FROM data.security_distribution_head h
        JOIN data.security_distribution_revision r USING(event_key,revision_id)
        WHERE r.parent_security_sid=ANY(CAST(:ids AS uuid[]))
          AND r.effective_session<=:through
        ORDER BY r.parent_security_sid,r.effective_session,r.event_key
    """), dict(ids=ids, known=known_at, through=through)).mappings()
    result = {}
    for row in rows:
        event = decode(row["document"])
        if event.fingerprint != row["fingerprint"] or event.revision_id != row["revision_id"]:
            raise ValueError("distribution_evidence_fingerprint_differs")
        if event.known_at > known_at or event.child_price_known_at > known_at:
            raise ValueError("distribution_valuation_newer_than_knowledge_cutoff")
        result.setdefault(event.parent_security_sid, []).append(event)
    return {sid: tuple(events) for sid, events in result.items()}


def read_distributions(engine, security_sids, *, known_at, through=date.max):
    with engine.connect() as connection:
        return pin_distributions(connection, security_sids, known_at=known_at, through=through)


def publish_distribution(engine, event, *, expected_revision_id):
    """Explicit reviewed publication, compare-and-swap; never infer rights from prices."""
    if engine.url.database != "style_rotation_v030_candidate":
        raise ValueError("distribution_requires_candidate")
    with engine.begin() as c:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                  dict(key="distribution:"+event.event_key))
        current = c.scalar(text("SELECT revision_id FROM data.security_distribution_head WHERE event_key=:key"),
                           dict(key=event.event_key))
        if current == event.revision_id:
            found = c.scalar(text("SELECT fingerprint FROM data.security_distribution_revision WHERE revision_id=:id"),
                             dict(id=current))
            if found != event.fingerprint:
                raise ValueError("distribution_revision_identity_collision")
            return False
        if current != expected_revision_id:
            raise ValueError("distribution_head_changed_retry")
        source = c.scalar(text("SELECT content_hash FROM data.source_snapshot WHERE snapshot_id=:id"),
                          dict(id=event.source_snapshot_id))
        completed = c.scalar(text("SELECT content_hash FROM data.source_snapshot WHERE snapshot_id=:id"),
                             dict(id=event.completion_snapshot_id))
        if event.completion_snapshot_id is None or completed != event.completion_fingerprint:
            raise ValueError("distribution_completion_evidence_missing")
        price = c.scalar(text("SELECT revision_fingerprint FROM data.dataset_revision WHERE dataset_revision_id=:id"),
                         dict(id=event.child_price_revision_id))
        if source != event.source_fingerprint or price != event.child_price_fingerprint:
            raise ValueError("distribution_registered_evidence_differs")
        c.execute(text("""INSERT INTO data.security_distribution_revision
            (revision_id,event_key,parent_security_sid,child_security_sid,effective_session,
             known_at,source_snapshot_id,fingerprint,document)
            VALUES(:revision_id,:event_key,:parent_security_sid,:child_security_sid,:effective_session,
                   :known_at,:source_snapshot_id,:fingerprint,CAST(:document AS jsonb))"""),
            {**asdict(event), "fingerprint":event.fingerprint,
             "document":json.dumps(asdict(event), default=str)})
        c.execute(text("""INSERT INTO data.security_distribution_head(event_key,revision_id)
            VALUES(:key,:id) ON CONFLICT(event_key) DO UPDATE SET revision_id=excluded.revision_id"""),
            dict(key=event.event_key,id=event.revision_id))
    return True


def apply_distribution_facts(frame, events):
    """Canonical correction from declared events, retaining exact source lineage.

    The source's pseudo-split rescales historical quotes but changes no mother
    share count. Reverse that coordinate, then record non-cash value separately.
    Input is one security with listing/session in columns; output remains so.
    """
    if not events:
        return frame
    from style_rotation.data.refresh.cleaning import build_total_return_panel
    result = frame.copy()
    result["session_date"] = pd.to_datetime(result.session_date)
    if set(result.security_sid.astype(str)) != {str(events[0].parent_security_sid)}:
        raise ValueError("distribution_parent_identity_differs")
    for event in events:
        day = result.session_date.dt.date
        affected = day == event.effective_session
        if not affected.any():
            # Later tails contain no event and use already corrected historical anchors.
            continue
        if affected.sum() != 1 or set(result.currency) != {event.currency}:
            raise ValueError("distribution_session_or_currency_differs")
        recorded = result.loc[affected, "distribution_revision_id"] if "distribution_revision_id" in result else ()
        if len(recorded) and recorded.iloc[0] == str(event.revision_id):
            continue
        ratio = float(result.loc[affected, "split_ratio"].iloc[0])
        if ratio:
            from style_rotation.data.market_numeric import numeric_equal
            if event.provider_adjustment_ratio is None or not numeric_equal(
                "split_ratio", ratio, float(event.provider_adjustment_ratio)
            ):
                raise ValueError("distribution_unreviewed_provider_split")
            before = day < event.effective_session
            for column in ("open_provider_split_normalized", "high_provider_split_normalized",
                           "low_provider_split_normalized", "close_provider_split_normalized",
                           "cash_dividend", "capital_gain_distribution"):
                if column in result:
                    result[column] = result[column].astype(float)
                    result.loc[before, column] *= ratio
            result["volume_provider_split_normalized"] = result["volume_provider_split_normalized"].astype(float)
            result.loc[before, "volume_provider_split_normalized"] /= ratio
            result.loc[affected, "split_ratio"] = 0.0
        # Physical closes are already restored by the parser. The simulator
        # recovers raw open from the same-row OHLC ratio, without a new global
        # nullable price column that would invalidate unrelated asset schemas.
        coordinate = float(result.loc[affected, "close_provider_split_normalized"].iloc[0]) / float(
            result.loc[affected, "close_as_traded"].iloc[0])
        if "security_distribution_value" not in result:
            result["security_distribution_value"] = 0.0
        result.loc[affected, "security_distribution_value"] = float(
            event.shares_per_parent * event.child_close) * coordinate
        result.loc[affected, "distribution_revision_id"] = str(event.revision_id)
    return build_total_return_panel(result.set_index(["listing_sid", "session_date"]).sort_index()).reset_index()


def maintain_distributions(engine, data_root):
    """Inside the publication boundary: revalue events and repair only changed mothers."""
    from dataclasses import replace
    from datetime import UTC
    from style_rotation.data.unified import UnifiedAssetData
    from style_rotation.data.market_numeric import numeric_equal
    service = UnifiedAssetData(engine, data_root, historical_assembly=True)
    with engine.connect() as c:
        ids = list(c.execute(text("SELECT DISTINCT parent_security_sid FROM data.security_distribution_revision")).scalars())
    events = read_distributions(engine, ids, known_at=datetime.now(UTC))
    result = dict(events=0, revised=0, repaired=0)
    for values in events.values():
        for event in values:
            result["events"] += 1
            child = service.security_reference(event.child_security_sid, as_of=datetime.now(UTC).date(), known_at=datetime.now(UTC))
            if len(child.parts) != 1:
                raise ValueError("distribution_child_listing_history_requires_review")
            part = child.parts[0]
            if part.dataset_revision_id != event.child_price_revision_id:
                quotes = service.read_security(child)
                row = quotes.loc[pd.to_datetime(quotes.session_date).dt.date.eq(event.effective_session)]
                if len(row) != 1:
                    raise ValueError("distribution_ex_date_child_quote_missing")
                row = row.iloc[0]
                child_close = Decimal(str(row.close_as_traded))
                child_open = Decimal(str(row.open_provider_split_normalized * row.close_as_traded / row.close_provider_split_normalized))
                if not (numeric_equal("close_as_traded", child_close, event.child_close)
                        and numeric_equal("open_as_traded", child_open, event.child_open)):
                    update = replace(event, child_open=child_open, child_close=child_close,
                        child_price_revision_id=part.dataset_revision_id,
                        child_price_fingerprint=part.revision_fingerprint,
                        child_price_known_at=part.knowledge_cutoff_at)
                    update = replace(update, revision_id=uuid5(NAMESPACE_URL, POLICY+sha256_hexdigest(
                        {k:v for k,v in asdict(update).items() if k != "revision_id"})))
                    publish_distribution(engine, update, expected_revision_id=event.revision_id)
                    event = update
                    result["revised"] += 1
            if repair_distribution_market(service, event):
                result["repaired"] += 1
    return result


def repair_distribution_market(service, event):
    from datetime import UTC
    from style_rotation.data.baseline import RevisionInput
    from style_rotation.data.market_correction import publish_correction
    ref = service.security_reference(event.parent_security_sid, as_of=datetime.now(UTC).date(), known_at=datetime.now(UTC))
    if len(ref.parts) != 1:
        raise ValueError("distribution_parent_listing_history_requires_review")
    part = ref.parts[0]
    old = service.read(part)
    on_date = pd.to_datetime(old.session_date).dt.date.eq(event.effective_session)
    if not on_date.any():
        return False  # The price has not arrived; consumers cannot invent it.
    if "distribution_revision_id" in old and set(old.loc[on_date,"distribution_revision_id"]) == {str(event.revision_id)}:
        return False
    corrected = apply_distribution_facts(old, ref.distributions)
    with service.engine.connect() as c:
        source = dict(c.execute(text("SELECT * FROM data.dataset_revision WHERE dataset_revision_id=:id"),
            dict(id=part.dataset_revision_id)).mappings().one())
        generation = c.scalar(text("SELECT generation FROM data.asset_dimension_head WHERE listing_sid=:id AND dimension_key='market_daily_bar'"), dict(id=part.listing_sid))
    source["knowledge_cutoff_at"] = max(source["knowledge_cutoff_at"], event.known_at, event.child_price_known_at)
    rid = publish_correction(service, corrected, part, source,
        ["reviewed_security_distribution:"+event.fingerprint], policy=POLICY,
        extra_inputs=(RevisionInput("source_snapshot", event.source_snapshot_id,event.source_fingerprint,"issuer_distribution",0),
                      RevisionInput("dataset_revision",event.child_price_revision_id,event.child_price_fingerprint,"distribution_valuation",1),
                      RevisionInput("source_snapshot",event.completion_snapshot_id,event.completion_fingerprint,"distribution_completed",2)))
    service.publish_market(part.listing_sid,rid,expected_generation=generation)
    return True
