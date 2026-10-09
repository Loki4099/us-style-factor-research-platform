from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from style_rotation.data.security_history import pin_security_histories


class Connection:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.calls = 0

    def connect(self):
        return self

    def execution_options(self, **kw):
        return self

    def begin(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, *args, **kw):
        self.calls += 1
        return SimpleNamespace(mappings=lambda: next(self.rows))


def case(*, cycle=False, future=False, ambiguous=False):
    sid, lid, rid = uuid4(), uuid4(), uuid4()
    known = datetime(2026, 10, 4, tzinfo=UTC)
    native = dict(
        security_sid=sid,
        listing_sid=lid,
        market_key="US",
        currency="USD",
        venue_mic="XNYS",
        dimension_key="market_daily_bar",
        dataset_revision_id=rid,
        revision_fingerprint="a" * 64,
        knowledge_cutoff_at=known,
    )
    history = dict(
        listing_sid=lid,
        dataset_revision_id=rid,
        revision_fingerprint="a" * 64,
        knowledge_cutoff_at=known,
        parent_dataset_revision_id=rid if cycle else None,
    )
    if future:
        native["knowledge_cutoff_at"] = known + timedelta(days=1)
    rows = [native]
    if ambiguous:
        rows.append({**native, "listing_sid": uuid4(), "currency": "CNY"})
    c = Connection([[], [], rows, [], [history]])
    return SimpleNamespace(engine=c), sid, known


@pytest.mark.parametrize(
    "flag,error",
    [
        ("cycle", "asset_history_cycle"),
        ("future", "asset_head_newer"),
        ("ambiguous", "security_has_multiple_listings"),
    ],
)
def test_batch_rejects_unsafe_references(flag, error):
    service, sid, known = case(**{flag: True})
    with pytest.raises(ValueError, match=error):
        pin_security_histories(service, (sid,), as_of=known.date(), known_at=known)
    assert service.engine.calls == 5


def test_batch_missing_explicit_and_empty_no_query():
    service, sid, known = case()
    missing = uuid4()
    pinned = pin_security_histories(
        service, (sid, missing, sid), as_of=known.date(), known_at=known
    )
    assert set(pinned) == {sid, missing}
    assert pinned[missing] is None
    assert pinned[sid].parts[0].security_sid == sid
    empty = SimpleNamespace(engine=None)
    assert pin_security_histories(empty, (), as_of=date.today(), known_at=known) == {}


def test_batched_status_still_checks_hash_and_security():
    from style_rotation.data.asset_status import AssetStatusRepository

    sid, rid = uuid4(), uuid4()
    reader = AssetStatusRepository(None)
    row = dict(security_sid=sid, evidence_document={}, content_fingerprint="0" * 64)
    with pytest.raises(ValueError, match="hash_mismatch"):
        reader._read(None, sid, rid, pinned=({rid: row}, {}))
    with pytest.raises(ValueError, match="identity_differs"):
        reader._read(None, uuid4(), rid, pinned=({rid: row}, {}))
