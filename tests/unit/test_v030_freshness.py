from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.ingestion.membership_head import verified_member_through
from style_rotation.runtime.freshness import rolling_inputs_current


def test_same_day_backtest_must_recompute_when_unified_inputs_change(monkeypatch):
    catalog = {"policy": "candidate_unified_inputs_v2", "prices": ["version-1"]}
    monkeypatch.setattr(
        "style_rotation.product.run_revision.candidate_inputs", lambda *a, **k: catalog
    )
    version = UUID(int=1)
    record = dict(
        product_version_id=version,
        input_fingerprint=sha256_hexdigest(
            dict(heads=sha256_hexdigest(catalog), version=version, evidence_schema=7)
        ),
    )
    assert rolling_inputs_current(None, record, unified=True, configuration={})
    catalog["prices"] = ["version-2"]
    assert not rolling_inputs_current(None, record, unified=True, configuration={})
    assert rolling_inputs_current(None, record, unified=False)


def test_member_verification_uses_observation_date_not_price_date():
    connection = Mock()
    connection.scalar.side_effect = [
        dict(
            policy="consecutive_production_membership_observation_v1",
            production_fact_release=str(UUID(int=2)),
        ),
        date(2026, 9, 28),
    ]
    engine = SimpleNamespace(connect=lambda: nullcontext(connection))
    ref = SimpleNamespace(membership_revision_id=UUID(int=1), coverage_end=date(2026, 9, 30))
    assert verified_member_through(engine, ref) == date(2026, 9, 28)


def test_new_member_pin_caps_unverified_tail_but_explicit_revision_remains_replayable(
    tmp_path, monkeypatch
):
    from dataclasses import replace
    from style_rotation.data.unified import UnifiedAssetData
    from tests.unit.test_v030_membership_head import reference

    ref = replace(reference(), coverage_end=date(2026, 9, 30))
    monkeypatch.setattr(
        "style_rotation.data.membership_history.pin_membership", lambda *a, **k: ref
    )
    monkeypatch.setattr(
        "style_rotation.data.ingestion.membership_head.verified_member_through",
        lambda *a: date(2026, 9, 28),
    )
    service = UnifiedAssetData(None, tmp_path)
    assert service.membership_reference(ref.universe_id).coverage_end == date(2026, 9, 28)
    assert (
        service.membership_reference(ref.universe_id, revision_id=ref.membership_revision_id) == ref
    )
