from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from scripts.publish_v024_research_asset_baseline import (
    _identity_scope,
    _research_eligibility,
    _resolve_spy_benchmark,
)


class _MembershipRows:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows

    def mappings(self) -> _MembershipRows:
        return self

    def __iter__(self) -> Iterator[dict[str, object]]:
        return iter(self._rows)


class _MembershipConnection:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self._rows = rows
        self.parameters: dict[str, object] | None = None

    def execute(self, _: object, parameters: dict[str, object]) -> _MembershipRows:
        self.parameters = parameters
        return _MembershipRows(self._rows)


class _MembershipEngine:
    def __init__(self, rows: list[dict[str, object]]) -> None:
        self.connection = _MembershipConnection(rows)

    def connect(self) -> Any:
        return nullcontext(self.connection)


def _canonical() -> pd.DataFrame:
    security_a = str(uuid.uuid5(uuid.NAMESPACE_URL, "eligibility-security-a"))
    security_b = str(uuid.uuid5(uuid.NAMESPACE_URL, "eligibility-security-b"))
    listing_a = str(uuid.uuid5(uuid.NAMESPACE_URL, "eligibility-listing-a"))
    listing_b = str(uuid.uuid5(uuid.NAMESPACE_URL, "eligibility-listing-b"))
    sessions = pd.to_datetime(["2026-01-02", "2026-01-05", "2026-01-06"])
    return pd.DataFrame(
        {
            "listing_sid": [listing_a] * 3 + [listing_b] * 3,
            "session_date": list(sessions) * 2,
            "security_sid": [security_a] * 3 + [security_b] * 3,
            "close_adj": [1.0] * 6,
        }
    ).set_index(["listing_sid", "session_date"])


def test_eligibility_reads_only_the_selected_membership_revision() -> None:
    canonical = _canonical()
    security_sid = uuid.UUID(str(canonical.iloc[0]["security_sid"]))
    membership_revision_id = uuid.uuid4()
    engine = _MembershipEngine(
        [
            {
                "security_sid": security_sid,
                "effective_from": date(2026, 1, 2),
                "effective_to": None,
            }
        ]
    )
    sessions = tuple(
        SimpleNamespace(session_date=value)
        for value in (date(2026, 1, 2), date(2026, 1, 5), date(2026, 1, 6))
    )

    eligibility, disclosure = _research_eligibility(
        engine,
        canonical,
        sessions,
        membership_revision_id=membership_revision_id,
        evaluation_start=date(2026, 1, 2),
        evaluation_end=date(2026, 1, 6),
        warmup_sessions=2,
    )

    assert engine.connection.parameters == {"membership_revision_id": membership_revision_id}
    assert len(eligibility) == 1
    assert eligibility[0].security_sid == security_sid
    assert eligibility[0].effective_from == date(2026, 1, 5)
    assert eligibility[0].effective_to == date(2026, 1, 7)
    assert disclosure["membership_security_count"] == 1
    assert disclosure["canonical_listing_count"] == 2


def test_spy_benchmark_and_scope_are_exact_identity_bindings() -> None:
    spy_security = str(uuid.uuid5(uuid.NAMESPACE_URL, "spy-security"))
    spy_listing = str(uuid.uuid5(uuid.NAMESPACE_URL, "spy-listing"))
    identities = pd.DataFrame(
        [
            {
                "security_sid": spy_security,
                "listing_sid": spy_listing,
                "provider_symbol": "SPY",
                "venue_mic": "ARCX",
                "currency": "USD",
                "calendar_key": "XNYS",
                "asset_class": "ETF",
                "instrument_type": "ETF",
            }
        ]
    )
    canonical = pd.DataFrame(
        {
            "listing_sid": [spy_listing],
            "session_date": pd.to_datetime(["2026-01-02"]),
            "security_sid": [spy_security],
            "close_adj": [1.0],
        }
    ).set_index(["listing_sid", "session_date"])

    benchmark = _resolve_spy_benchmark(identities, canonical)

    assert benchmark["benchmark_key"] == "spy_total_return"
    assert benchmark["security_sid"] == spy_security
    assert benchmark["listing_sid"] == spy_listing
    assert _identity_scope(identities) == {
        "market_region": "US",
        "venue_mics": ["ARCX"],
        "currencies": ["USD"],
        "calendar_keys": ["XNYS"],
        "asset_classes": ["etf"],
        "instrument_types": ["etf"],
    }

    with pytest.raises(ValueError, match="exactly one SPY"):
        _resolve_spy_benchmark(pd.concat([identities, identities]), canonical)
