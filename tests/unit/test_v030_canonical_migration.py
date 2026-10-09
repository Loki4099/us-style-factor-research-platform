from datetime import date
from uuid import uuid4

import pandas as pd
import pytest

from style_rotation.data.complete_history import require_complete_history
from style_rotation.data.listing_identity import validate_listing_pair


def sample():
    a, b = uuid4(), uuid4()
    frame = pd.DataFrame(
        dict(
            listing_sid=[str(a)] * 3,
            security_sid=[str(b)] * 3,
            session_date=pd.to_datetime(["2026-09-30", "2026-10-01", "2026-10-02"]),
            currency=["USD"] * 3,
        )
    )
    return frame, dict(listing_sid=a, security_sid=b, currency="USD", target=date(2026, 10, 2))


def test_complete_history_keeps_every_existing_session():
    frame, kw = sample()
    got = require_complete_history(frame, frame.iloc[:2], **kw)
    assert len(got) == 3
    with pytest.raises(ValueError, match="lose_existing_sessions"):
        require_complete_history(frame.iloc[1:], frame, **kw)


@pytest.mark.parametrize(
    "field,value,reason",
    [
        ("listing_sid", "other", "identity"),
        ("security_sid", "other", "identity"),
        ("currency", "CNY", "currency"),
    ],
)
def test_full_history_cannot_substitute_another_identity(field, value, reason):
    frame, kw = sample()
    old = frame.copy()
    frame.loc[0, field] = value
    with pytest.raises(ValueError, match=reason):
        require_complete_history(frame, old, **kw)


def test_full_history_cannot_duplicate_or_miss_target():
    frame, kw = sample()
    with pytest.raises(ValueError, match="duplicate"):
        require_complete_history(pd.concat([frame, frame.iloc[:1]]), frame, **kw)
    with pytest.raises(ValueError, match="target_not_reached"):
        require_complete_history(frame.iloc[:2], frame.iloc[:2], **kw)
    with pytest.raises(ValueError, match="after_target"):
        require_complete_history(frame, frame, **dict(kw, target=date(2026, 10, 1)))


def pair():
    old = dict(
        listing_sid=uuid4(),
        security_sid=uuid4(),
        market_key="US",
        currency="USD",
        calendar_key="XNYS",
        valid_from=date(2004, 12, 31),
        valid_to=None,
        venue_mic="UNRESOLVED",
    )
    return old, dict(old, listing_sid=uuid4(), venue_mic="XNYS")


def test_import_alias_is_not_real_venue_transition():
    a, b = pair()
    validate_listing_pair(a, b)
    a["venue_mic"] = "XNAS"
    with pytest.raises(ValueError, match="not_import_alias"):
        validate_listing_pair(a, b)


@pytest.mark.parametrize(
    "field,value",
    [
        ("security_sid", uuid4()),
        ("currency", "CNY"),
        ("market_key", "CN"),
        ("calendar_key", "XNAS"),
        ("valid_from", date(2005, 1, 1)),
        ("valid_to", date(2026, 1, 1)),
    ],
)
def test_listing_merge_requires_all_identity_metadata(field, value):
    a, b = pair()
    b[field] = value
    with pytest.raises(ValueError, match="metadata_differs:" + field):
        validate_listing_pair(a, b)


def yahoo_boundary_payload(orphan_day="2017-09-04"):
    import json
    from datetime import datetime

    def stamp(day):
        return int(datetime.fromisoformat(day + "T16:00:00+00:00").timestamp())

    days = ["2017-09-01", "2019-06-11", "2019-06-12"]
    return json.dumps(
        dict(
            chart=dict(
                error=None,
                result=[
                    dict(
                        meta=dict(
                            symbol="AMCR", currency="USD", exchangeTimezoneName="America/New_York"
                        ),
                        timestamp=[stamp(d) for d in days],
                        indicators=dict(
                            quote=[
                                dict(
                                    open=[10] * 3,
                                    high=[10] * 3,
                                    low=[10] * 3,
                                    close=[10] * 3,
                                    volume=[100] * 3,
                                )
                            ]
                        ),
                        events=dict(
                            dividends={
                                str(stamp(orphan_day)): dict(date=stamp(orphan_day), amount=0.1)
                            }
                        ),
                    )
                ],
            )
        )
    ).encode()


def test_listing_boundary_excludes_unverified_predecessor_not_in_range_errors():
    import hashlib

    from style_rotation.data.etf.canonical import parse_yahoo_chart_snapshot

    def parse(payload, boundary):
        return parse_yahoo_chart_snapshot(
            payload,
            symbol="AMCR",
            listing_sid="l",
            security_sid="s",
            payload_sha256=hashlib.sha256(payload).hexdigest(),
            listing_start=boundary,
        )

    raw = yahoo_boundary_payload()
    with pytest.raises(ValueError, match="no matching market bar"):
        parse(raw, None)
    cleaned = parse(raw, date(2019, 6, 11))
    assert [r["session_date"] for r in cleaned.rows] == ["2019-06-11", "2019-06-12"]
    assert any(f["rule_code"] == "outside_listing_history_excluded" for f in cleaned.findings)
    # Inside the genuine listing period, missing-action bars must still block.
    with pytest.raises(ValueError, match="no matching market bar"):
        parse(raw, date(2017, 9, 1))
    with pytest.raises(ValueError, match="no bars within listing history"):
        parse(raw, date(2020, 1, 1))


def test_listing_date_alone_cannot_authorize_history_loss():
    from contextlib import nullcontext
    from types import SimpleNamespace as NS

    from style_rotation.data.complete_history import qualified_prior_sessions

    frame, kw = sample()
    engine = NS(connect=lambda: nullcontext(NS(execute=lambda *a, **k: NS(mappings=lambda: []))))
    result, boundary = qualified_prior_sessions(
        engine, dict(listing_sid=kw["listing_sid"], valid_from=date(2026, 10, 1)), frame
    )
    assert result.equals(frame)
    assert boundary is None


def test_replayed_old_capture_cannot_overwrite_newer_asset_facts():
    from style_rotation.data.asset_adoption import existing_source_dominates

    frame, _ = sample()
    frame["source_as_of_at"] = pd.Timestamp("2026-10-03", tz="UTC")
    old = frame.copy()
    old["source_as_of_at"] += pd.Timedelta(days=1)
    assert existing_source_dominates(old, frame)
    assert not existing_source_dominates(frame, old)
    assert not existing_source_dominates(frame, frame)
    assert not existing_source_dominates(old.iloc[:2], frame)


def test_real_venue_transfer_splits_states_instead_of_reviving_old_listing():
    from dataclasses import dataclass

    from style_rotation.data.listing_identity import temporal_listing_states

    @dataclass(frozen=True)
    class State:
        listing_sid: str
        effective_from: date
        effective_to: date

    original = State("nyse", date(2004, 12, 31), date(2026, 10, 6))
    transfers = [
        dict(from_listing_sid="nyse", to_listing_sid="nasdaq", effective_from=date(2025, 12, 9))
    ]
    rows = temporal_listing_states((original,), transfers)
    assert rows == (
        State("nyse", date(2004, 12, 31), date(2025, 12, 9)),
        State("nasdaq", date(2025, 12, 9), date(2026, 10, 6)),
    )
    assert temporal_listing_states(rows, transfers) == rows
    assert original.effective_from == date(2004, 12, 31)


def test_reference_publication_cannot_predate_selected_dataset():
    from datetime import UTC, datetime
    from types import SimpleNamespace as NS

    from style_rotation.data.ingestion.compatibility_references import publication_knowledge_cutoff

    t = [datetime(2026, 10, 6, h, tzinfo=UTC) for h in (6, 8, 10)]
    old = NS(
        knowledge_cutoff_at=t[0],
        bindings=(NS(dataset_role="benchmark_market", knowledge_cutoff_at=t[2]),),
    )
    current = NS(knowledge_cutoff_at=t[1])
    assert publication_knowledge_cutoff(old, current, {}) == t[2]
    # Only the selected replacement participates; an unbound former source does not.
    replacement = NS(knowledge_cutoff_at=t[0])
    assert publication_knowledge_cutoff(old, current, {"benchmark_market": replacement}) == t[1]
