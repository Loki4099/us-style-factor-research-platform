"""Raw-first ingestion and immutable asset history, without research/live tables."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.lake import BlobStore
from style_rotation.data.providers.snapshots import RawFetch


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("evidence times must be timezone-aware")


def _safe_metadata(value: object) -> None:
    """Reject credential-bearing metadata instead of silently persisting secrets."""
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = str(key).lower().replace("-", "_")
            if any(
                word in normalized
                for word in (
                    "authorization",
                    "password",
                    "secret",
                    "token",
                    "cookie",
                    "api_key",
                    "apikey",
                )
            ):
                raise ValueError("credentials cannot be stored in request/response metadata")
            _safe_metadata(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _safe_metadata(item)
    elif isinstance(value, str) and ("://" in value):
        from urllib.parse import parse_qsl, urlsplit

        url = urlsplit(value)
        if url.username or url.password:
            raise ValueError("authenticated URL cannot be archived as metadata")
        _safe_metadata(dict(parse_qsl(url.query)))


@dataclass(frozen=True)
class MarketBar:
    listing_sid: uuid.UUID
    session_date: date
    price_basis: str
    currency: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    def validate(self) -> None:
        if self.price_basis not in {"as_traded", "provider_split_normalized"}:
            raise ValueError("price basis must be explicit")
        for name in ("open", "high", "low", "close", "volume"):
            value = getattr(self, name)
            scale = 8 if name == "volume" else 18
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError("market values must be finite Decimal values")
            if value < 0 or (name != "volume" and value == 0):
                raise ValueError("invalid price or volume")
            whole, _, fraction = format(value, "f").lstrip("-").partition(".")
            if len(fraction.rstrip("0")) > scale or len(whole.lstrip("0")) > 38 - scale:
                raise ValueError("market value exceeds storage precision")
        if (
            self.high < max(self.open, self.close)
            or self.low > min(self.open, self.close)
            or self.high < self.low
        ):
            raise ValueError("invalid OHLC ordering")


@dataclass(frozen=True)
class CorporateAction:
    listing_sid: uuid.UUID
    source_event_key: str
    event_kind: str
    effective_session: date
    cash_amount: Decimal | None = None
    currency: str | None = None
    split_ratio: Decimal | None = None

    def validate(self) -> None:
        if not self.source_event_key:
            raise ValueError("stable provider event key is required")
        for value in (self.cash_amount, self.split_ratio):
            if value is not None and (not isinstance(value, Decimal) or not value.is_finite()):
                raise ValueError("corporate action values must be finite Decimals")
        if self.event_kind in {"cash_dividend", "capital_gain_distribution"}:
            if (
                self.cash_amount is None
                or self.cash_amount < 0
                or not self.currency
                or self.split_ratio is not None
            ):
                raise ValueError("invalid cash action")
        elif self.event_kind == "split":
            if self.split_ratio is None or self.split_ratio <= 0 or self.cash_amount is not None:
                raise ValueError("invalid split")
        elif self.event_kind == "adjustment_evidence":
            if self.cash_amount is not None or self.split_ratio is not None:
                raise ValueError("adjustment evidence is not a cash or split event")
        else:
            raise ValueError("unsupported action kind")


class IngestionRepository:
    """Candidate-only until publication and compatibility gates are completed."""

    def __init__(self, engine: Engine | Connection, lake: BlobStore) -> None:
        url = engine.engine.url if isinstance(engine, Connection) else engine.url
        if url.database != "style_rotation_v030_candidate":
            raise ValueError("ingestion writes require the v0.30 candidate database")
        self.engine, self.lake = engine, lake

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        if isinstance(self.engine, Connection):
            with self.engine.begin_nested():
                yield self.engine
        else:
            with self.engine.begin() as connection:
                yield connection

    def register_source(
        self, source_key: str, provider_key: str, dataset_key: str, adapter_version: str
    ) -> None:
        contract = dict(
            source_key=source_key,
            provider_key=provider_key,
            dataset_key=dataset_key,
            adapter_version=adapter_version,
        )
        fingerprint = sha256_hexdigest(contract)
        with self.transaction() as c:
            c.execute(
                text("""INSERT INTO ops.collection_source
                (source_key,provider_key,dataset_key,adapter_version,contract_fingerprint,
minimum_request_spacing_ms,request_timeout_seconds,maximum_attempts,policy_document)
                VALUES
(:source_key,:provider_key,:dataset_key,:adapter_version,:fingerprint,1000,30,4,'{}')
                ON CONFLICT (source_key) DO NOTHING"""),
                {**contract, "fingerprint": fingerprint},
            )
            existing = c.scalar(
                text(
                    "SELECT contract_fingerprint FROM ops.collection_source WHERE source_key=:key"
                ),
                {"key": source_key},
            )
            if existing != fingerprint:
                raise ValueError("source contract changed; use a new source_key")

    def capture(
        self,
        raw: RawFetch,
        *,
        series_key: str,
        subject_key: str,
        observation_id: uuid.UUID | None = None,
    ) -> uuid.UUID:
        """No parser, dataset definition or asset identity is required to land raw bytes."""
        for value in (raw.requested_at, raw.fetched_at, raw.as_of_at):
            _aware(value)
        if raw.fetched_at < raw.requested_at:
            raise ValueError("fetched time precedes requested time")
        _safe_metadata(raw.request_parameters)
        _safe_metadata(raw.response_metadata)
        snapshot_id = observation_id or uuid.uuid4()
        artifact_id = uuid.uuid5(snapshot_id, "raw-capture-artifact")
        # Files are durable first. A failed DB transaction leaves a detectable orphan,
        # never a committed row referring to bytes that were not written.
        blob = self.lake.put(raw.payload)
        metadata = dict(
            series_key=series_key,
            subject_key=subject_key,
            request=raw.request_parameters,
            response=raw.response_metadata,
        )
        fingerprint = sha256_hexdigest(
            dict(
                observation_id=snapshot_id,
                content_hash=blob.content_hash,
                requested_at=raw.requested_at,
                fetched_at=raw.fetched_at,
                as_of_at=raw.as_of_at,
                media_type=raw.media_type,
                metadata=metadata,
            )
        )
        with self.transaction() as c:
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": str(snapshot_id)},
            )
            existing = c.scalar(
                text("SELECT semantic_fingerprint FROM lineage.artifact WHERE artifact_id=:id"),
                {"id": artifact_id},
            )
            if existing is not None:
                if existing != fingerprint:
                    raise ValueError("observation_id cannot be reused for different evidence")
                return snapshot_id
            c.execute(
                text("""INSERT INTO data.raw_blob VALUES
                (:hash,:path,:size,:media,:at) ON CONFLICT (content_hash) DO NOTHING"""),
                dict(
                    hash=blob.content_hash,
                    path=blob.relative_path,
                    size=blob.byte_count,
                    media=raw.media_type,
                    at=datetime.now(UTC),
                ),
            )
            c.execute(
                text("""INSERT INTO lineage.artifact
(artifact_id,artifact_type,artifact_key,semantic_fingerprint,content_hash,storage_uri,metadata_document,published_at)
                VALUES (:id,'raw_capture',:key,:fingerprint,:hash,:uri,CAST(:metadata AS
jsonb),:at)"""),
                dict(
                    id=artifact_id,
                    key=f"{series_key}:{subject_key}:{snapshot_id}",
                    fingerprint=fingerprint,
                    hash=blob.content_hash,
                    uri=self.lake.uri(blob.content_hash),
                    metadata=_json(metadata),
                    at=raw.fetched_at,
                ),
            )
            c.execute(
                text("""INSERT INTO data.source_snapshot
(snapshot_id,artifact_id,content_hash,series_key,series_version,subject_identity,subject_key,
requested_at,fetched_at,as_of_at,media_type,byte_count,object_uri,request_parameters,response_metadata)
                VALUES
(:id,:artifact,:hash,:series,1,'provider_subject',:subject,:requested,:fetched,:asof,
                        :media,:size,:uri,CAST(:request AS jsonb),CAST(:response AS
jsonb))"""),
                dict(
                    id=snapshot_id,
                    artifact=artifact_id,
                    hash=blob.content_hash,
                    series=series_key,
                    subject=subject_key,
                    requested=raw.requested_at,
                    fetched=raw.fetched_at,
                    asof=raw.as_of_at,
                    media=raw.media_type,
                    size=blob.byte_count,
                    uri=self.lake.uri(blob.content_hash),
                    request=_json(raw.request_parameters),
                    response=_json(raw.response_metadata),
                ),
            )
            c.execute(
                text("INSERT INTO data.source_snapshot_blob VALUES (:id,'response',0,:hash)"),
                {"id": snapshot_id, "hash": blob.content_hash},
            )
        return snapshot_id

    def append_bars(
        self,
        bars: list[MarketBar],
        *,
        source_key: str,
        snapshot_id: uuid.UUID,
        parser_version: str,
        source_published_at: datetime | None = None,
    ) -> list[uuid.UUID]:
        if not parser_version:
            raise ValueError("parser version is required")
        if source_published_at is not None:
            _aware(source_published_at)
        keys = set()
        for bar in bars:
            bar.validate()
            key = (bar.listing_sid, bar.session_date, bar.price_basis)
            if key in keys:
                raise ValueError("duplicate asset session in one batch")
            keys.add(key)
        result = []
        with self.transaction() as c:
            snapshot = (
                c.execute(
                    text(
                        "SELECT fetched_at,content_hash FROM data.source_snapshot WHERE "
                        "snapshot_id=:id"
                    ),
                    {"id": snapshot_id},
                )
                .mappings()
                .one()
            )
            # Verify the raw object before accepting facts; missing bytes cannot enter publication.
            self.lake.read(snapshot["content_hash"])
            for bar in sorted(
                bars, key=lambda b: (str(b.listing_sid), b.session_date, b.price_basis)
            ):
                values = asdict(bar)
                identity = dict(
                    listing_sid=bar.listing_sid,
                    session_date=bar.session_date,
                    source_key=source_key,
                    price_basis=bar.price_basis,
                )
                c.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                    {"key": sha256_hexdigest(identity)},
                )
                fingerprint = sha256_hexdigest(
                    {**values, "source_published_at": source_published_at}
                )
                params = {
                    **values,
                    "source_key": source_key,
                    "snapshot": snapshot_id,
                    "parser": parser_version,
                    "fingerprint": fingerprint,
                    "observed": snapshot["fetched_at"],
                    "published": source_published_at,
                }
                previous = (
                    c.execute(
                        text("""
SELECT observation_id,content_fingerprint,parser_version,first_observed_at
                    FROM data.market_observation_revision WHERE listing_sid=:listing_sid
                    AND session_date=:session_date AND source_key=:source_key AND
price_basis=:price_basis
                    ORDER BY recorded_at DESC,observation_id DESC LIMIT 1"""),
                        params,
                    )
                    .mappings()
                    .first()
                )
                if (
                    previous
                    and previous["content_fingerprint"] == fingerprint
                    and previous["parser_version"] == parser_version
                ):
                    result.append(previous["observation_id"])
                    continue
                # Same evidence replay is idempotent; a new snapshot can restore A after B.
                existing = c.scalar(
                    text("""SELECT observation_id FROM data.market_observation_revision
                    WHERE listing_sid=:listing_sid AND session_date=:session_date AND
source_key=:source_key
                    AND price_basis=:price_basis AND parser_version=:parser AND
source_snapshot_id=:snapshot
                    AND content_fingerprint=:fingerprint"""),
                    params,
                )
                if existing:
                    result.append(existing)
                    continue
                if previous and snapshot["fetched_at"] < previous["first_observed_at"]:
                    raise ValueError("out-of-order correction cannot replace a newer observation")
                oid = uuid.uuid4()
                c.execute(
                    text("""INSERT INTO data.market_observation_revision
(observation_id,listing_sid,session_date,interval_key,source_key,source_snapshot_id,price_basis,currency,
open,high,low,close,volume,source_published_at,first_observed_at,parser_version,content_fingerprint,predecessor_id,recorded_at)
                    VALUES
(:id,:listing_sid,:session_date,'1d',:source_key,:snapshot,:price_basis,:currency,
:open,:high,:low,:close,:volume,:published,:observed,:parser,:fingerprint,:previous,clock_timestamp())"""),
                    {
                        **params,
                        "id": oid,
                        "previous": previous["observation_id"] if previous else None,
                    },
                )
                result.append(oid)
        return result

    def append_actions(
        self,
        actions: tuple[CorporateAction, ...],
        *,
        source_key: str,
        snapshot_id: uuid.UUID,
        parser_version: str,
        evidence: dict[str, Any],
    ) -> tuple[uuid.UUID, ...]:
        # Verify immutable bytes once for this bounded batch, not once per historical dividend.
        with self.transaction() as c:
            content_hash = c.scalar(
                text("SELECT content_hash FROM data.source_snapshot WHERE snapshot_id=:id"),
                {"id": snapshot_id},
            )
            if content_hash is None:
                raise ValueError("raw capture is required before actions")
        self.lake.read(content_hash)
        return tuple(
            self._append_action(
                action,
                source_key=source_key,
                snapshot_id=snapshot_id,
                parser_version=parser_version,
                evidence=evidence,
                verify_raw=False,
            )
            for action in actions
        )

    def append_action(
        self,
        action: CorporateAction,
        *,
        source_key: str,
        snapshot_id: uuid.UUID,
        parser_version: str,
        evidence: dict[str, Any],
    ) -> uuid.UUID:
        return self._append_action(
            action,
            source_key=source_key,
            snapshot_id=snapshot_id,
            parser_version=parser_version,
            evidence=evidence,
            verify_raw=True,
        )

    def _append_action(
        self,
        action: CorporateAction,
        *,
        source_key: str,
        snapshot_id: uuid.UUID,
        parser_version: str,
        evidence: dict[str, Any],
        verify_raw: bool,
    ) -> uuid.UUID:
        action.validate()
        if not parser_version:
            raise ValueError("parser version required")
        _safe_metadata(evidence)
        params = {
            **asdict(action),
            "source": source_key,
            "snapshot": snapshot_id,
            "parser": parser_version,
            "evidence": _json(evidence),
        }
        fingerprint = sha256_hexdigest({**asdict(action), "evidence": evidence})
        params["fingerprint"] = fingerprint
        identity = dict(
            listing=action.listing_sid, source=source_key, event=action.source_event_key
        )
        with self.transaction() as c:
            observed = c.scalar(
                text("SELECT fetched_at FROM data.source_snapshot WHERE snapshot_id=:id"),
                {"id": snapshot_id},
            )
            if observed is None:
                raise ValueError("raw capture is required before actions")
            content_hash = c.scalar(
                text("SELECT content_hash FROM data.source_snapshot WHERE snapshot_id=:id"),
                {"id": snapshot_id},
            )
            if verify_raw:
                self.lake.read(content_hash)
            c.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": sha256_hexdigest(identity)},
            )
            where = (
                "listing_sid=:listing_sid AND source_key=:source AND "
                "source_event_key=:source_event_key"
            )
            previous = (
                c.execute(
                    text(
                        "SELECT * FROM data.corporate_action_revision WHERE "
                        + where
                        + " ORDER BY recorded_at DESC,action_revision_id DESC LIMIT 1"
                    ),
                    params,
                )
                .mappings()
                .first()
            )
            if (
                previous
                and previous["content_fingerprint"] == fingerprint
                and previous["parser_version"] == parser_version
            ):
                return uuid.UUID(str(previous["action_revision_id"]))
            existing = c.scalar(
                text(
                    "SELECT action_revision_id FROM data.corporate_action_revision WHERE "
                    + where
                    + " AND source_snapshot_id=:snapshot AND parser_version=:parser "
                    "AND content_fingerprint=:fingerprint"
                ),
                params,
            )
            if existing:
                return uuid.UUID(str(existing))
            if previous and observed < previous["first_observed_at"]:
                raise ValueError("out-of-order action correction")
            action_id = uuid.uuid4()
            c.execute(
                text("""INSERT INTO data.corporate_action_revision
(action_revision_id,listing_sid,source_key,source_event_key,event_kind,effective_session,
source_snapshot_id,first_observed_at,cash_amount,currency,split_ratio,evidence_document,
                 parser_version,content_fingerprint,predecessor_id,recorded_at)
                VALUES
(:id,:listing_sid,:source,:source_event_key,:event_kind,:effective_session,:snapshot,
                  :observed,:cash_amount,:currency,:split_ratio,CAST(:evidence AS
jsonb),:parser,:fingerprint,
                  :previous,clock_timestamp())"""),
                {
                    **params,
                    "id": action_id,
                    "observed": observed,
                    "previous": previous["action_revision_id"] if previous else None,
                },
            )
            return action_id

    def history(
        self,
        listing_sid: uuid.UUID,
        *,
        start: date,
        end_exclusive: date,
        source_key: str,
        price_basis: str,
        known_at: datetime,
    ) -> list[dict[str, Any]]:
        """The same series feeds historical research and current consumers.

        This is first-seen replay, not a claim of historical provider PIT. Parser
        corrections recorded after the cutoff are excluded even for old snapshots.
        """
        _aware(known_at)
        with self.transaction() as c:
            return [
                dict(r)
                for r in c.execute(
                    text("""SELECT * FROM (
                SELECT m.*,row_number() OVER (PARTITION BY session_date ORDER BY
recorded_at DESC,observation_id DESC) AS rank
                FROM data.market_observation_revision m WHERE listing_sid=:listing AND
session_date>=:start
                AND session_date<:end AND source_key=:source AND price_basis=:basis
                AND first_observed_at<=:cutoff AND recorded_at<=:cutoff
                AND (source_published_at IS NULL OR source_published_at<=:cutoff)
                ) x WHERE rank=1 ORDER BY session_date"""),
                    dict(
                        listing=listing_sid,
                        start=start,
                        end=end_exclusive,
                        source=source_key,
                        basis=price_basis,
                        cutoff=known_at,
                    ),
                ).mappings()
            ]

    def reconcile(self) -> dict[str, Any]:
        physical = self.lake.inventory()
        with self.transaction() as c:
            registered = [
                dict(r) for r in c.execute(text("SELECT * FROM data.raw_blob")).mappings()
            ]
        expected = {r["relative_path"]: (r["byte_count"], r["content_hash"]) for r in registered}
        missing = sorted(set(expected) - set(physical))
        corrupt = sorted(p for p in set(expected) & set(physical) if expected[p] != physical[p])
        orphan = sorted(set(physical) - set(expected))
        return dict(
            status="passed" if not (missing or corrupt or orphan) else "attention",
            registered_objects=len(expected),
            physical_objects=len(physical),
            missing=missing,
            corrupt=corrupt,
            orphan=orphan,
            total_bytes=sum(v[0] for v in physical.values()),
        )
