from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pandas as pd
import pytest

from style_rotation.data.asset_availability import (
    AssetAvailabilityReference,
    AssetStatusInterval,
    AssetStatusReference,
    legacy_status_reference,
    read_availability,
)
from style_rotation.data.investment_scope import InvestmentScope
from style_rotation.data.membership_history import MemberInterval
from style_rotation.data.security_history import SecurityHistoryReference
from style_rotation.data.unified import AssetDataReference
from style_rotation.experiment.unified_eligibility import resolve_investment_eligibility
from tests.unit.test_v030_unified_eligibility import A, B, D, history

KNOWN = datetime(2026, 9, 30, tzinfo=UTC)


def interval(start=D[0], stop=D[-1] + timedelta(days=1), **kw):
    return replace(AssetStatusInterval(start, stop, True, True, True, False, KNOWN, ()), **kw)


def status(intervals=None):
    return AssetStatusReference(
        A,
        "reviewed_fixture",
        UUID(int=9),
        "a" * 64,
        KNOWN,
        intervals if intervals is not None else (interval(),),
    )


class Assets:
    def __init__(self):
        self.frame = pd.DataFrame(
            dict(
                security_sid=[str(A)] * len(D),
                session_date=D,
                close_adj=[10.0] * len(D),
                close_as_traded=[10.0] * len(D),
            )
        )
        self.ref = SecurityHistoryReference(
            A,
            D[-1],
            KNOWN,
            (
                AssetDataReference(
                    A, UUID(int=11), "market_daily_bar", UUID(int=12), "b" * 64, KNOWN
                ),
            ),
            (),
        )

    def security_reference(self, sid, *, as_of, known_at):
        if sid != A:
            raise LookupError("security_history_missing")
        return replace(self.ref, as_of=as_of, knowledge_cutoff=known_at)

    def read_security(self, reference):
        assert reference == self.ref
        return self.frame.copy()


def read(assets, states):
    return read_availability(assets, AssetAvailabilityReference(A, assets.ref, states), sessions=D)


def test_price_missing_and_suspension_are_separate_facts():
    assets = Assets()
    assets.frame = assets.frame.drop(index=3)
    states = status((interval(stop=D[4]), interval(D[4], D[5], is_tradable=False), interval(D[5])))
    result = read(assets, states)
    assert D[3] not in result.availability.usable_sessions
    assert D[3] in result.availability.tradable_sessions
    assert D[4] in result.availability.usable_sessions
    assert D[4] not in result.availability.tradable_sessions
    assert not result.unknown_trading_sessions


def test_prices_cannot_supply_unknown_trading_status():
    result = read(Assets(), None)
    assert result.availability.usable_sessions == D
    assert result.availability.tradable_sessions == ()
    assert result.unknown_trading_sessions == D
    bounded = read(Assets(), status((interval(D[2], D[4]),)))
    assert bounded.availability.usable_sessions == D
    assert bounded.availability.tradable_sessions == D[2:4]


def test_quarantine_survives_new_prices_and_expired_state_until_explicit_recovery():
    states = status((interval(stop=D[2]), interval(D[2], D[3], quarantined=True)))
    blocked = read(Assets(), states)
    assert blocked.valid_price_sessions == D
    assert blocked.quarantined_sessions == D[2:]
    assert blocked.availability.usable_sessions == D[:2]
    # Even when the requested calendar starts AFTER the quarantine interval.
    late = read_availability(Assets(), blocked.reference, sessions=D[4:])
    assert late.quarantined_sessions == D[4:]
    reviewed = replace(states, intervals=states.intervals + (interval(D[6]),))
    recovered = read(Assets(), reviewed)
    assert recovered.availability.usable_sessions == D[:2] + D[6:]
    assert recovered.reference.fingerprint != blocked.reference.fingerprint


def test_invalid_prices_and_duplicates_are_not_forward_filled():
    assets = Assets()
    assets.frame.loc[:3, "close_adj"] = [float("nan"), 0, float("inf"), -1]
    assets.frame["close_as_traded"] = assets.frame["close_as_traded"].astype(object)
    assets.frame.loc[4, "close_as_traded"] = "invalid"
    result = read(assets, status())
    assert result.valid_price_sessions == D[5:]
    assert result.availability.tradable_sessions == D
    assets.frame = pd.concat([assets.frame, assets.frame.iloc[-1:]], ignore_index=True)
    with pytest.raises(ValueError, match="price_dates_invalid"):
        read(assets, status())


def test_legacy_bridge_does_not_treat_index_exit_as_untradable():
    state = SimpleNamespace(
        security_sid=A,
        effective_from=D[0],
        effective_to=None,
        is_member=False,
        population_available=False,
        data_admitted=True,
        has_usable_market_data=True,
        is_tradable=True,
        observed_at=KNOWN,
        reason_codes=("historical_member_exit_holding_only",),
        valuation_state="available",
    )
    pool = SimpleNamespace(
        profile="research_backtest",
        coverage_start=D[0],
        coverage_end=D[3],
        asset_states=(state,),
        asset_pool_revision_id=UUID(int=19),
        release_fingerprint="d" * 64,
        knowledge_cutoff_at=KNOWN,
    )
    ref = legacy_status_reference(pool, A)
    result = read(Assets(), ref)
    assert ref.source_kind == "legacy_pool_state_bridge_v1"
    assert result.availability.tradable_sessions == D[:4]
    assert result.unknown_trading_sessions == D[4:]
    assert result.availability.usable_sessions == D
    pool.profile = "production_current"
    snapshot = read(Assets(), legacy_status_reference(pool, A))
    assert snapshot.availability.tradable_sessions == (D[3],)
    assert snapshot.unknown_trading_sessions == D[:3] + D[4:]
    state.is_tradable = False
    state.data_admitted = False  # The legacy aggregate conflated trading and data.
    suspended = read(Assets(), legacy_status_reference(pool, A))
    assert D[3] in suspended.availability.usable_sessions
    assert suspended.availability.tradable_sessions == ()


def resolve(assets, selected, states, known=KNOWN):
    return resolve_investment_eligibility(
        assets,
        selected,
        states,
        known_at=known,
        sessions=D,
        factor_history_sessions=2,
        model_readiness_sessions=0,
    )


def test_real_reader_path_uses_pre_entry_history_and_pinned_replay(monkeypatch):
    selected = history((MemberInterval(A, D[3]),))
    assets = Assets()
    result = resolve(assets, selected, (status(),))
    assert result.qualification.timeline.start_qualified == (
        False,
        False,
        False,
        True,
        True,
        True,
        True,
        True,
    )
    repeated = resolve(assets, selected, (status(),), known=KNOWN + timedelta(hours=1))
    assert result == repeated
    monkeypatch.setattr(assets, "security_reference", lambda *a, **kw: pytest.fail("head lookup"))
    replay = read_availability(assets, result.asset_inputs[0].reference, sessions=D)
    assert replay == result.asset_inputs[0]


def test_missing_head_preserves_population_but_other_errors_fail(monkeypatch):
    selected = InvestmentScope("manual_members", security_sids=(A, B)).timeline(
        None, start=D[0], end=D[-1]
    )
    assets = Assets()
    result = resolve(assets, selected, (status(),))
    assert result.qualification.timeline.expected_member_counts == (2,) * len(D)
    assert not any(result.qualification.timeline.start_qualified)
    assert result.asset_inputs[1].reference.price is None

    def corrupt(*a, **kw):
        raise LookupError("source_file_missing")

    monkeypatch.setattr(assets, "security_reference", corrupt)
    with pytest.raises(LookupError, match="source_file_missing"):
        resolve(assets, selected, (status(),))


def test_evidence_bounds_identity_and_conflicts_are_rejected():
    with pytest.raises(ValueError, match="overlap"):
        status((interval(), interval()))
    with pytest.raises(ValueError, match="identity_mismatch"):
        AssetAvailabilityReference(B, Assets().ref, status())
    selected = InvestmentScope("manual_members", security_sids=(A,)).timeline(
        None, start=D[0], end=D[-1]
    )
    with pytest.raises(ValueError, match="duplicate"):
        resolve(Assets(), selected, (status(), status()))
    with pytest.raises(ValueError, match="newer_than"):
        resolve(Assets(), selected, (status(),), known=KNOWN - timedelta(days=1))


def test_narrow_availability_reuses_verified_wider_read_without_hiding_corruption(
    tmp_path, monkeypatch
):
    from style_rotation.data.unified import UnifiedAssetData

    source = Assets()
    service = UnifiedAssetData(None, tmp_path)
    reads, verifies = [], []
    monkeypatch.setattr(
        service, "read_security", lambda ref, **kwargs: (reads.append(ref), source.frame.copy())[1]
    )
    monkeypatch.setattr(service, "_verify_security_files", lambda ref: verifies.append(ref))
    states = status((interval(stop=D[2]), interval(D[2], quarantined=True)))
    reference = AssetAvailabilityReference(A, source.ref, states)
    full = service.availability_read(reference, sessions=D)
    narrowed = service.availability_read(reference, sessions=D[1:])
    assert narrowed == read_availability(source, reference, sessions=D[1:])
    assert len(reads) == len(verifies) == 1
    assert narrowed.quarantined_sessions == full.quarantined_sessions

    def corrupted(ref):
        raise ValueError("Dataset revision object hash differs")

    monkeypatch.setattr(service, "_verify_security_files", corrupted)
    with pytest.raises(ValueError, match="hash differs"):
        service.availability_read(reference, sessions=D[1:])


def test_batched_availability_preserves_missing_members_and_rechecks_cached_files(
    tmp_path, monkeypatch
):
    from style_rotation.data.unified import UnifiedAssetData

    source = Assets()
    service = UnifiedAssetData(None, tmp_path)
    states = status((interval(stop=D[2]), interval(D[2], quarantined=True)))
    refs = (
        AssetAvailabilityReference(A, source.ref, states),
        AssetAvailabilityReference(B, None, None),
    )
    reads = []

    def batch(prices, **kwargs):
        for price in prices:
            reads.append(price)
            yield price, source.frame.copy()

    monkeypatch.setattr(service, "iter_security_frames", batch)
    monkeypatch.setattr(
        service, "_verify_security_files_many",
        lambda refs: [service._verify_security_files(ref) for ref in refs],
    )
    monkeypatch.setattr(service, "_verify_security_files", lambda _: None)
    actual = service.availability_many(refs, sessions=D)
    expected = tuple(read_availability(source, ref, sessions=D) for ref in refs)
    assert actual == expected
    assert actual[1].availability.usable_sessions == ()
    assert actual[1].unknown_trading_sessions == D
    narrowed = service.availability_many(refs, sessions=D[1:])
    assert narrowed == tuple(read_availability(source, ref, sessions=D[1:]) for ref in refs)
    assert reads == [source.ref]

    def corrupt(_):
        raise ValueError("Dataset revision object hash differs")

    monkeypatch.setattr(service, "_verify_security_files", corrupt)
    with pytest.raises(ValueError, match="hash differs"):
        service.availability_many(refs, sessions=D)
