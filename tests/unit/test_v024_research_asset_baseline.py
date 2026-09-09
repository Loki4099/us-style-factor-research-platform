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
    _research_asset_states,
    _resolve_spy_benchmark,
)
from style_rotation.data.asset_pool import _canonical_lifecycle_settlement, _display_symbol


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


def test_asset_directory_projects_cn_internal_identity_to_local_symbol() -> None:
    assert _display_symbol("cn:xshg:510300", market_key="CN") == "510300"
    assert _display_symbol("v024:spy", market_key="US") == "SPY"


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


def test_lifecycle_settlement_resolves_only_explicit_legacy_successor_aliases() -> None:
    legacy_sid = str(uuid.uuid4())
    canonical_sid = uuid.uuid4()
    document = {
        "settlement_legs": [
            {"kind": "cash", "amount": 145.0},
            {"kind": "stock", "target_security_id": legacy_sid, "quantity": 0.8378},
        ]
    }

    resolved, fingerprint = _canonical_lifecycle_settlement(
        document,
        evidence_fingerprint="a" * 64,
        aliases={legacy_sid: (canonical_sid, "b" * 64)},
    )

    assert resolved is not document
    assert document["settlement_legs"][1]["target_security_id"] == legacy_sid
    assert resolved is not None
    assert resolved["settlement_legs"][1]["target_security_id"] == str(canonical_sid)
    assert resolved["v024_successor_identity_resolution"] == [
        {
            "source_target_security_id": legacy_sid,
            "canonical_target_security_id": str(canonical_sid),
            "alias_evidence_fingerprint": "b" * 64,
        }
    ]
    assert fingerprint != "a" * 64
    assert len(fingerprint) == 64


def test_lifecycle_settlement_does_not_guess_unmapped_successor_identity() -> None:
    legacy_sid = str(uuid.uuid4())
    document = {
        "settlement_legs": [
            {"kind": "stock", "target_security_id": legacy_sid, "quantity": 1.0}
        ]
    }

    resolved, fingerprint = _canonical_lifecycle_settlement(
        document,
        evidence_fingerprint="c" * 64,
        aliases={},
    )

    assert resolved == document
    assert "v024_successor_identity_resolution" not in resolved
    assert fingerprint == "c" * 64


def test_asset_state_reads_only_the_selected_membership_revision_without_fixed_warmup() -> None:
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

    asset_states, disclosure = _research_asset_states(
        engine,
        canonical,
        sessions,
        membership_revision_id=membership_revision_id,
        asset_state_start=date(2026, 1, 2),
        evaluation_end=date(2026, 1, 6),
    )

    assert engine.connection.parameters == {"membership_revision_id": membership_revision_id}
    assert len(asset_states) == 1
    assert asset_states[0].security_sid == security_sid
    assert asset_states[0].effective_from == date(2026, 1, 2)
    assert asset_states[0].effective_to == date(2026, 1, 7)
    assert asset_states[0].has_usable_market_data is True
    assert disclosure["membership_security_count"] == 1
    assert disclosure["canonical_listing_count"] == 2


def test_asset_state_makes_an_internal_missing_bar_an_explicit_frozen_interval() -> None:
    canonical = _canonical()
    security_sid = uuid.UUID(str(canonical.iloc[0]["security_sid"]))
    selected = canonical.loc[
        canonical["security_sid"].astype(str).eq(str(security_sid))
    ].reset_index()
    selected = selected.loc[
        selected["session_date"].dt.date != date(2026, 1, 5)
    ].set_index(["listing_sid", "session_date"])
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

    asset_states, disclosure = _research_asset_states(
        engine,
        selected,
        sessions,
        membership_revision_id=membership_revision_id,
        asset_state_start=date(2026, 1, 2),
        evaluation_end=date(2026, 1, 6),
    )

    assert len(asset_states) == 3
    frozen = asset_states[1]
    assert frozen.effective_from == date(2026, 1, 5)
    assert frozen.effective_to == date(2026, 1, 6)
    assert frozen.has_usable_market_data is False
    assert frozen.is_tradable is False
    assert frozen.valuation_state == "frozen_last_legal_close"
    assert frozen.reason_codes == ("temporary_missing_market_bar",)
    assert disclosure["temporary_frozen_gap_session_count"] == 1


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
                "market_key": "US",
                "currency": "USD",
                "calendar_key": "XNYS",
                "instrument_family": "etf",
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
        "market_keys": ["US"],
        "venue_mics": ["ARCX"],
        "currencies": ["USD"],
        "calendar_keys": ["XNYS"],
        "instrument_families": ["etf"],
    }

    with pytest.raises(ValueError, match="exactly one SPY"):
        _resolve_spy_benchmark(pd.concat([identities, identities]), canonical)
