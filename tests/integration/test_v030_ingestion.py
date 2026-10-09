"""Candidate integration checks: all database fixtures roll back after each test."""

import hashlib
import json
import os
import uuid
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from style_rotation.data.ingestion.lake import Blob, blob_path
from style_rotation.data.ingestion.repository import CorporateAction, IngestionRepository, MarketBar
from style_rotation.data.providers.snapshots import RawFetch

pytestmark = pytest.mark.integration


class MemoryLake:
    def __init__(self):
        self.objects = {}

    def put(self, payload):
        h = hashlib.sha256(payload).hexdigest()
        self.objects[blob_path(h)] = payload
        return Blob(h, blob_path(h), len(payload))

    def read(self, h):
        data = self.objects[blob_path(h)]
        if hashlib.sha256(data).hexdigest() != h:
            raise ValueError("hash mismatch")
        return data

    def inventory(self):
        return {p: (len(b), hashlib.sha256(b).hexdigest()) for p, b in self.objects.items()}

    def uri(self, h):
        return "memory://" + blob_path(h)


@pytest.fixture
def setup():
    if os.getenv("MIGRATORYBIRD_P1_TEST") != "1":
        pytest.skip("explicit candidate database tests are disabled")
    cfg = json.loads(Path("deployment/active-runtime.json").read_bytes())
    engine = create_engine(
        make_url(cfg["database_url"]).set(database="style_rotation_v030_candidate")
    )
    with engine.connect() as c:
        transaction = c.begin()
        lake = MemoryLake()
        repo = IngestionRepository(c, lake)
        listing = c.scalar(text("SELECT listing_sid FROM catalog.listing LIMIT 1"))
        dataset = c.scalar(text("SELECT dataset_key FROM data.dataset_definition LIMIT 1"))
        source = "test:" + str(uuid.uuid4())
        repo.register_source(source, "test", dataset, "1")
        yield repo, lake, c, listing, source
        transaction.rollback()
    engine.dispose()


def raw(payload=b'{"unparsed":true}', delta=0):
    now = datetime.now(UTC) - timedelta(seconds=10 - delta)
    return RawFetch(now, now, now, "application/json", {}, {"adapter": "test"}, payload)


def bar(listing, close="10"):
    return MarketBar(
        listing,
        date(2026, 9, 18),
        "as_traded",
        "USD",
        Decimal(10),
        Decimal(12),
        Decimal(8),
        Decimal(close),
        Decimal(100),
    )


def test_raw_first_unparsed_and_empty_response(setup):
    repo, lake, c, _, _ = setup
    before = c.scalar(text("SELECT count(*) FROM data.market_observation_revision"))
    one = repo.capture(raw(b""), series_key="unregistered.news", subject_key="unknown-subject")
    two = repo.capture(raw(b""), series_key="unregistered.news", subject_key="unknown-subject")
    assert one != two and len(lake.objects) == 1
    assert c.scalar(text("SELECT count(*) FROM data.market_observation_revision")) == before
    assert (
        c.scalar(
            text("SELECT byte_count FROM data.source_snapshot WHERE snapshot_id=:id"), {"id": one}
        )
        == 0
    )


def test_capture_idempotency_and_conflicting_identity(setup):
    repo, lake, *_ = setup
    observation = uuid.uuid4()
    response = raw()
    assert (
        repo.capture(response, series_key="test", subject_key="test", observation_id=observation)
        == observation
    )
    assert (
        repo.capture(response, series_key="test", subject_key="test", observation_id=observation)
        == observation
    )
    with pytest.raises(ValueError, match="reused"):
        repo.capture(
            replace(response, payload=b"different"),
            series_key="test",
            subject_key="test",
            observation_id=observation,
        )
    assert repo.reconcile()["orphan"]  # DB rejection cannot create a dangling reference.


def test_revisions_a_b_a_and_same_history_reader(setup):
    repo, _, c, listing, source = setup
    ids = []
    for i, value in enumerate(["10", "11", "10"]):
        snapshot = repo.capture(
            raw(str(i).encode(), i), series_key="test", subject_key=str(listing)
        )
        args = dict(source_key=source, snapshot_id=snapshot, parser_version="1")
        oid = repo.append_bars([bar(listing, value)], **args)[0]
        assert repo.append_bars([bar(listing, value)], **args) == [oid]
        ids.append(oid)
        if i == 0:
            cutoff = c.scalar(text("SELECT clock_timestamp()"))
    assert len(set(ids)) == 3
    args = dict(
        start=date(2026, 1, 1),
        end_exclusive=date(2026, 10, 1),
        source_key=source,
        price_basis="as_traded",
    )
    old = repo.history(listing, known_at=cutoff, **args)
    latest = repo.history(listing, known_at=datetime.now(UTC), **args)
    assert old[0]["observation_id"] == ids[0]
    assert latest[0]["observation_id"] == ids[-1]
    assert latest[0]["predecessor_id"] == ids[-2]


def test_bad_batch_does_not_partially_insert_and_raw_is_retained(setup):
    repo, _, c, listing, source = setup
    snapshot = repo.capture(raw(), series_key="test", subject_key=str(listing))
    with pytest.raises(ValueError, match="OHLC"):
        repo.append_bars(
            [bar(listing), bar(listing, "15")],
            source_key=source,
            snapshot_id=snapshot,
            parser_version="1",
        )
    assert (
        c.scalar(
            text("SELECT count(*) FROM data.market_observation_revision WHERE source_key=:s"),
            {"s": source},
        )
        == 0
    )
    assert (
        c.scalar(text("SELECT 1 FROM data.source_snapshot WHERE snapshot_id=:id"), {"id": snapshot})
        == 1
    )


def test_missing_or_corrupt_raw_blocks_facts(setup):
    repo, lake, _, listing, source = setup
    snapshot = repo.capture(raw(), series_key="test", subject_key=str(listing))
    lake.objects[next(iter(lake.objects))] = b"corrupt"
    with pytest.raises(ValueError, match="hash"):
        repo.append_bars(
            [bar(listing)], source_key=source, snapshot_id=snapshot, parser_version="1"
        )
    assert repo.reconcile()["corrupt"]
    lake.objects.clear()
    assert repo.reconcile()["missing"]


def test_company_action_revisions_and_invalid_split(setup):
    repo, _, c, listing, source = setup
    action = CorporateAction(
        listing, "dividend:2026-09-18", "cash_dividend", date(2026, 9, 18), Decimal("1"), "USD"
    )
    snapshots = [
        repo.capture(raw(str(i).encode(), i), series_key="test", subject_key=str(listing))
        for i in range(3)
    ]
    ids = []
    for i, amount in enumerate(["1", "2", "1"]):
        args = dict(source_key=source, snapshot_id=snapshots[i], parser_version="1", evidence={})
        current = replace(action, cash_amount=Decimal(amount))
        oid = repo.append_action(current, **args)
        assert repo.append_action(current, **args) == oid
        ids.append(oid)
    assert len(set(ids)) == 3
    assert (
        c.scalar(
            text(
                "SELECT predecessor_id FROM data.corporate_action_revision WHERE "
                "action_revision_id=:id"
            ),
            {"id": ids[-1]},
        )
        == ids[-2]
    )
    with pytest.raises(ValueError, match="split"):
        repo.append_action(
            replace(action, event_kind="split", cash_amount=None, split_ratio=Decimal(0)), **args
        )


def test_source_semantics_are_immutable(setup):
    repo, _, c, _, source = setup
    dataset = c.scalar(
        text("SELECT dataset_key FROM ops.collection_source WHERE source_key=:s"), {"s": source}
    )
    with pytest.raises(ValueError, match="changed"):
        repo.register_source(source, "other-provider", dataset, "1")


def test_secrets_are_rejected_before_raw_write(setup):
    repo, lake, *_ = setup
    for metadata in [{"Authorization": "Bearer test"}, {"url": "https://example.com?api_key=test"}]:
        with pytest.raises(ValueError, match="credentials"):
            repo.capture(
                replace(raw(), request_parameters=metadata), series_key="test", subject_key="test"
            )
    assert lake.objects == {}


def test_snapshot_cache_needs_target_coverage_after_short_ttl(setup):
    from style_rotation.data.ingestion.pipeline import LakeSnapshots

    repo, lake, c, listing, source = setup
    observed = datetime.now(UTC) - timedelta(minutes=10)
    request = type(
        "Request",
        (),
        dict(
            subject_key=str(listing),
            request_fingerprint="cache-proof",
            end_exclusive=date(2026, 9, 19),
        ),
    )()
    evidence = RawFetch(
        observed,
        observed,
        observed,
        "application/json",
        {"request_fingerprint": request.request_fingerprint},
        {"provider_key": "test-provider", "parser_version": "test"},
        b"{}",
    )
    snapshot = repo.capture(evidence, series_key="cache-test", subject_key=str(listing))
    service = LakeSnapshots(repo)
    assert service.reuse_exact(provider_key="test-provider", request=request) is None
    repo.append_bars([bar(listing)], source_key=source, snapshot_id=snapshot, parser_version="test")
    publication, response = service.reuse_exact(provider_key="test-provider", request=request)
    assert publication.snapshot_id == snapshot and response.payload == b"{}"
    request.end_exclusive = date(2026, 9, 20)
    assert service.reuse_exact(provider_key="test-provider", request=request) is None


def test_action_batch_rejects_corrupt_evidence_before_writing(setup):
    repo, lake, c, listing, source = setup
    snapshot = repo.capture(raw(), series_key="batch-test", subject_key=str(listing))
    digest = c.scalar(
        text("SELECT content_hash FROM data.source_snapshot WHERE snapshot_id=:id"),
        dict(id=snapshot),
    )
    lake.objects[blob_path(digest)] = b"corrupt"
    action = CorporateAction(
        listing, "batch:dividend", "cash_dividend", date(2026, 9, 18), Decimal("1"), "USD", None
    )
    with pytest.raises(ValueError, match="hash mismatch"):
        repo.append_actions(
            (action,), source_key=source, snapshot_id=snapshot, parser_version="test", evidence={}
        )
    assert (
        c.scalar(
            text("SELECT count(*) FROM data.corporate_action_revision WHERE source_key=:key"),
            dict(key=source),
        )
        == 0
    )


def test_failed_action_rolls_back_atomic_market_batch(setup):
    repo, lake, connection, listing, source = setup
    snapshot = repo.capture(raw(), series_key="test", subject_key="asset")
    before = connection.scalar(text("SELECT count(*) FROM data.market_observation_revision"))
    invalid = CorporateAction(
        listing, "invalid-action", "split", date(2026, 9, 18), split_ratio=Decimal(-1)
    )
    with pytest.raises(ValueError), connection.begin_nested():
        repo.append_bars(
            [bar(listing)], source_key=source, snapshot_id=snapshot, parser_version="test"
        )
        repo.append_actions(
            (invalid,), source_key=source, snapshot_id=snapshot, parser_version="test", evidence={}
        )
    assert (
        connection.scalar(text("SELECT count(*) FROM data.market_observation_revision")) == before
    )
