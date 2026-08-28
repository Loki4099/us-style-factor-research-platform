from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.multi_market import (
    LISTING_NAMESPACE_UUID,
    SECURITY_NAMESPACE_UUID,
    ArtifactInventory,
    ArtifactInventoryEntry,
    ArtifactObjectRef,
    BootstrapManifest,
    CalendarRef,
    CnCanonicalDailyBar,
    CnDailyBarStatusSidecar,
    CoverageSummary,
    ImportLedger,
    ImportLedgerEvent,
    MarketDataVolumeView,
    MarketProfile,
    MarketScopedObjectRef,
    PolicyRef,
    PublicationBinding,
    PublicationCoordinate,
    PublicationEntry,
    PublicationRef,
    PublicationResolver,
    QualitySummary,
    SecurityListingIdentity,
    SourceSnapshot,
    SourceSnapshotRef,
    assert_single_market,
    build_cn_etf_identity,
    build_wp0_contract_bundle,
    build_wp0_router,
    cn_market_profile,
    normalize_cn_observation_status,
    us_market_profile,
)

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "v0.23/contracts/multi_market_wp0.v0.23.1.json"
EVIDENCE = ROOT / "v0.23/evidence/multi_market_wp0_contract.v0.23.1.20260828.json"
SHA_A = "a" * 64
SHA_B = "b" * 64
SHA_C = "c" * 64


def _ref(
    market: str = "CN",
    publication_type: str = "canonical_daily_bar_dataset",
    key: str | None = None,
    *,
    semantic: str = SHA_A,
    content: str = SHA_B,
) -> PublicationRef:
    return PublicationRef.model_validate(
        {
            "coordinate": {
                "market_key": market,
                "publication_type": publication_type,
                "publication_key": key or f"{market.lower()}.shared.object.v1",
                "version_number": 1,
            },
            "semantic_fingerprint": semantic,
            "content_hash": content,
        }
    )


def _source() -> SourceSnapshotRef:
    return SourceSnapshotRef(
        publication_ref=_ref("CN", "source_snapshot", "cn.baostock.510050.raw.v1")
    )


def _calendar(market: str = "CN", mic: str = "xshg") -> CalendarRef:
    return CalendarRef(
        publication_ref=_ref(market, "calendar", f"{market.lower()}.calendar.{mic}.v1")
    )


def _policy(kind: str, market: str = "CN") -> PolicyRef:
    publication_type = {
        "cleaning": "cleaning_policy",
        "adjustment": "adjustment_policy",
        "price_limit": "price_limit_policy",
        "status": "status_policy",
        "volume_normalization": "volume_normalization_policy",
    }[kind]
    return PolicyRef.model_validate(
        {
            "policy_kind": kind,
            "publication_ref": _ref(market, publication_type, f"{market.lower()}.policy.{kind}.v1"),
        }
    )


def _identity(**overrides: object) -> SecurityListingIdentity:
    values: dict[str, object] = {
        "mic": "XSHG",
        "local_code": "510050",
        "first_listed_date": date(2005, 2, 23),
        "economic_security_source_key": "cn:fund-master:sse:510050:2005-02-23",
        "listing_occurrence_key": "cn:xshg:510050:occurrence:2005-02-23",
    }
    values.update(overrides)
    return build_cn_etf_identity(**values)  # type: ignore[arg-type]


def _bar() -> dict[str, object]:
    identity = _identity()
    return {
        "security_sid": identity.security_sid,
        "listing_sid": identity.listing_sid,
        "session_date": date(2026, 8, 27),
        "raw_open": Decimal("2.70"),
        "raw_high": Decimal("2.75"),
        "raw_low": Decimal("2.68"),
        "raw_close": Decimal("2.72"),
        "raw_preclose": Decimal("2.69"),
        "raw_volume": Decimal("123456"),
        "raw_amount": Decimal("335000.12"),
        "raw_price_unit": "CNY_PER_FUND_SHARE",
        "raw_volume_unit": "BAOSTOCK_PROVIDER_NATIVE_DECLARED_UNITS",
        "raw_amount_unit": "CNY_PROVIDER_NATIVE",
        "provider_trade_status": "1",
        "provider_pct_chg": Decimal("1.1152"),
        "provider_turn": Decimal("0.42"),
        "provider_hfq_open": Decimal("4.70"),
        "provider_hfq_high": Decimal("4.75"),
        "provider_hfq_low": Decimal("4.68"),
        "provider_hfq_close": Decimal("4.72"),
        "provider_hfq_preclose": Decimal("4.69"),
        "adjustment_factor": Decimal("1.735"),
        "available_at": datetime(2026, 8, 27, 16, 30, tzinfo=UTC),
        "raw_source_snapshot_ref": _source(),
        "provider_hfq_source_snapshot_ref": SourceSnapshotRef(
            publication_ref=_ref("CN", "source_snapshot", "cn.baostock.510050.hfq.v1")
        ),
        "calendar_ref": _calendar(),
        "cleaning_policy_ref": _policy("cleaning"),
        "adjustment_policy_ref": _policy("adjustment"),
        "row_fingerprint": SHA_C,
    }


def _status() -> dict[str, object]:
    return {
        "security_sid": _identity().security_sid,
        "listing_sid": _identity().listing_sid,
        "session_date": date(2026, 8, 27),
        "listing_status": "active",
        "observation_status": "normal_trade",
        "trade_status_source": "baostock.tradestatus",
        "provider_trade_status": "1",
        "limit_observation": "normal",
        "raw_reference_close": Decimal("2.69"),
        "raw_limit_up": Decimal("2.959"),
        "raw_limit_down": Decimal("2.421"),
        "tick_size": Decimal("0.001"),
        "price_limit_rule_version": "cn.etf.limit.v1",
        "is_st": False,
        "available_at": datetime(2026, 8, 27, 16, 30, tzinfo=UTC),
        "raw_source_snapshot_ref": _source(),
        "asset_registry_ref": {
            "publication_ref": _ref("CN", "asset_registry", "cn.registry.etf.v1")
        },
        "calendar_ref": _calendar(),
        "cleaning_policy_ref": _policy("cleaning"),
        "status_policy_ref": _policy("status"),
        "price_limit_policy_ref": _policy("price_limit"),
        "row_fingerprint": SHA_C,
    }


def _artifact(key: str, digest: str = SHA_A) -> ArtifactInventoryEntry:
    return ArtifactInventoryEntry(
        artifact_key=key,
        relative_path=f"quality/{key.replace('.', '-')}.json",
        partition_key=f"{key}.partition",
        object_ref=ArtifactObjectRef(
            store_authority="mbl-local-v1",
            media_type="application/json",
            content_hash=digest,
            byte_size=10,
            storage_uri=f"payload-object://sha256/{digest}.json",
        ),
        role="quality",
        row_count=1,
    )


def _manifest_payload() -> dict[str, Any]:
    registry = _ref("CN", "asset_registry", "cn.registry.etf.v1")
    bars = _ref("CN", "canonical_daily_bar_dataset", "cn.dataset.daily-bar.v1")
    return {
        "publication_ref": _ref("CN", "bootstrap_manifest", "cn.bootstrap.aetf00.v1"),
        "producer": "houniao",
        "producer_task": "wp0-contract-fixture",
        "producer_version": "v0.23",
        "software_version": "v0.23.1",
        "producer_git_commit": "1" * 40,
        "created_at": datetime(2026, 8, 28, tzinfo=UTC),
        "contract_hash": SHA_C,
        "market_contract_ref": _ref("CN", "market_contract", "cn.market.contract.v1"),
        "policy_refs": (_policy("cleaning"), _policy("adjustment"), _policy("price_limit")),
        "publication_entries": (
            PublicationEntry(publication_ref=registry, artifact_keys=("cn.artifact.registry",)),
            PublicationEntry(
                publication_ref=bars,
                dependencies=(registry.coordinate,),
                artifact_keys=("cn.artifact.bars",),
            ),
        ),
        "artifact_inventory": ArtifactInventory(
            entries=(
                _artifact("cn.artifact.registry", SHA_A),
                _artifact("cn.artifact.bars", SHA_B),
            )
        ),
        "bundle_file_paths": (
            "quality/cn-artifact-registry.json",
            "quality/cn-artifact-bars.json",
        ),
        "coverage": CoverageSummary(
            start_date=date(2005, 2, 23),
            end_date=date(2026, 8, 27),
            listing_count=1,
            bar_row_count=5000,
            status_row_count=5000,
            last_complete_session=date(2026, 8, 27),
        ),
        "quality": QualitySummary(qa_suite_version="aetf00.v1", gate_status="PASS"),
        "import_mode": "bootstrap_research_candidate",
    }


def test_market_profiles_contain_semantics_not_lifecycle_or_deployment() -> None:
    cn = cn_market_profile()
    assert (cn.market_key, cn.currency, cn.timezone) == ("CN", "CNY", "Asia/Shanghai")
    forbidden = {"status", "landing", "active", "database_name", "principal", "default_language"}
    assert not forbidden.intersection(MarketProfile.model_fields)
    for field in forbidden:
        with pytest.raises(ValidationError):
            MarketProfile.model_validate({**cn.model_dump(mode="json"), field: "bad"})


def test_market_profiles_bind_strict_calendar_and_policy_refs() -> None:
    cn = cn_market_profile()
    assert {ref.publication_ref.coordinate.publication_key for ref in cn.calendar_refs} == {
        "cn.calendar.xshg.v1",
        "cn.calendar.xshe.v1",
    }
    payload = cn.model_dump(mode="json")
    payload["cleaning_policy_ref"] = _policy("cleaning", "US").model_dump(mode="json")
    with pytest.raises(ValidationError, match="exact market"):
        MarketProfile.model_validate(payload)
    with pytest.raises(ValidationError):
        CalendarRef(publication_ref=_ref("CN", "source_snapshot", "cn.bad.calendar.v1"))


def test_us_profile_rejects_cross_market_semantic_combinations() -> None:
    payload = us_market_profile().model_dump(mode="json")
    payload["currency"] = "CNY"
    with pytest.raises(ValidationError, match="combination"):
        MarketProfile.model_validate(payload)


def test_publication_coordinate_and_integrity_are_separate_and_portable() -> None:
    ref = _ref()
    assert ref.coordinate.identity.keys() == {
        "schema_version",
        "authority",
        "market_key",
        "publication_type",
        "publication_key",
        "contract_version",
        "version_number",
    }
    assert "database" not in json.dumps(ref.business_identity)
    assert "uuid" not in json.dumps(ref.business_identity)
    assert ref.canonical_uri.startswith("mbl://publication/migratory-bird/CN/")


def test_publication_coordinate_rejects_casing_alias_and_wrong_namespace() -> None:
    for market, key in (("cn", "cn.shared.v1"), ("CN", "CN.shared.v1"), ("CN", "us.shared.v1")):
        with pytest.raises(ValidationError):
            PublicationCoordinate.model_validate(
                {
                    "market_key": market,
                    "publication_type": "universe",
                    "publication_key": key,
                    "version_number": 1,
                }
            )


def test_same_coordinate_different_hash_is_hard_conflict() -> None:
    router = build_wp0_router(us_database_name="explicit_us")
    first = _ref(content=SHA_A)
    second = _ref(content=SHA_B)
    assert first.coordinate == second.coordinate and first.fingerprint != second.fingerprint
    with pytest.raises(ValueError, match="coordinate integrity conflict"):
        PublicationResolver(
            router,
            bindings=(
                PublicationBinding(first, "cn_landing", "research", uuid.uuid4(), "published"),
                PublicationBinding(second, "cn_landing", "product", uuid.uuid4(), "published"),
            ),
        )


def test_duplicate_coordinate_binding_and_exact_ref_mismatch_fail() -> None:
    router = build_wp0_router(us_database_name="explicit_us")
    ref = _ref()
    binding = PublicationBinding(ref, "cn_landing", "research", uuid.uuid4(), "published")
    with pytest.raises(ValueError, match="Duplicate"):
        PublicationResolver(router, bindings=(binding, binding))
    resolver = PublicationResolver(router, bindings=(binding,))
    drift = _ref(content=SHA_C)
    with pytest.raises(ValueError, match="integrity"):
        resolver.resolve(drift, market_key="CN", plane="research")


def test_router_fail_closed_and_cn_product_forbidden() -> None:
    router = build_wp0_router(us_database_name="explicit_us")
    with pytest.raises(ValueError, match="required"):
        router.route(market_key=None, plane="research")
    with pytest.raises(LookupError, match="Unknown market"):
        router.route(market_key="AU", plane="research")
    with pytest.raises(PermissionError):
        router.route(market_key="CN", plane="product")


def test_resolver_cannot_cross_market_or_plane() -> None:
    router = build_wp0_router(us_database_name="explicit_us")
    ref = _ref()
    resolver = PublicationResolver(
        router,
        bindings=(PublicationBinding(ref, "cn_landing", "research", uuid.uuid4(), "published"),),
    )
    assert resolver.resolve(ref, market_key="CN", plane="research").reference == ref
    with pytest.raises(ValueError, match="market"):
        resolver.resolve(ref, market_key="US", plane="research")
    with pytest.raises(PermissionError):
        resolver.resolve(ref, market_key="CN", plane="product")


def test_code_reuse_changes_security_and_listing_sid() -> None:
    first = _identity()
    reused = _identity(
        first_listed_date=date(2035, 1, 4),
        economic_security_source_key="cn:fund-master:sse:510050:2035-01-04",
        listing_occurrence_key="cn:xshg:510050:occurrence:2035-01-04",
    )
    assert first.security_key == reused.security_key
    assert first.security_sid != reused.security_sid
    assert first.listing_sid != reused.listing_sid


def test_same_security_distinct_listing_occurrence_changes_listing_only() -> None:
    first = _identity()
    occurrence = _identity(
        first_listed_date=date(2030, 1, 2),
        listing_occurrence_key="cn:xshg:510050:occurrence:2030-01-02",
    )
    assert first.security_sid == occurrence.security_sid
    assert first.listing_sid != occurrence.listing_sid


def test_same_economic_security_and_listing_is_fully_deterministic() -> None:
    assert _identity() == _identity()


def test_identity_namespace_and_preimage_are_machine_frozen() -> None:
    identity = _identity()
    assert identity.security_sid == uuid.uuid5(SECURITY_NAMESPACE_UUID, identity.security_preimage)
    assert identity.listing_sid == uuid.uuid5(LISTING_NAMESPACE_UUID, identity.listing_preimage)
    assert "\x1f" in identity.security_preimage and "2005-02-23" in identity.listing_preimage


def test_us_identity_rejects_cn_currency_timezone_calendar_or_deployment() -> None:
    security_preimage = "mbl.security.v1\x1fUS\x1fus:sec-master:spy"
    security_sid = uuid.uuid5(SECURITY_NAMESPACE_UUID, security_preimage)
    listing_preimage = (
        f"mbl.listing.v1\x1f{security_sid}\x1fARCX\x1f1993-01-29"
        "\x1fus:arcx:spy:occurrence:1993-01-29"
    )
    payload = {
        "market_key": "US",
        "security_key": "us:arcx:spy",
        "listing_key": "us:arcx:spy:primary",
        "economic_security_source_key": "us:sec-master:spy",
        "listing_occurrence_key": "us:arcx:spy:occurrence:1993-01-29",
        "security_sid": security_sid,
        "listing_sid": uuid.uuid5(LISTING_NAMESPACE_UUID, listing_preimage),
        "mic": "ARCX",
        "local_code": "SPY",
        "first_listed_date": date(1993, 1, 29),
        "valid_from": date(1993, 1, 29),
        "currency": "USD",
        "timezone": "America/New_York",
        "calendar_key": "XNYS",
        "deployment_scope": "existing_us_compatibility",
    }
    assert SecurityListingIdentity.model_validate(payload).mic == "ARCX"
    for field, bad in (
        ("currency", "CNY"),
        ("timezone", "Asia/Shanghai"),
        ("calendar_key", "XSHG"),
        ("deployment_scope", "research_only"),
    ):
        with pytest.raises(ValidationError, match="US identity"):
            SecurityListingIdentity.model_validate({**payload, field: bad})


def test_bar_and_status_primary_key_is_listing_occurrence_plus_session() -> None:
    bar = CnCanonicalDailyBar.model_validate(_bar())
    status = CnDailyBarStatusSidecar.model_validate(_status())
    assert bar.fact_key == status.fact_key == (_identity().listing_sid, date(2026, 8, 27))
    assert "security_key" not in CnCanonicalDailyBar.model_fields


def test_bar_has_complete_provider_facts_units_and_lineage() -> None:
    bar = CnCanonicalDailyBar.model_validate(_bar())
    assert bar.raw_preclose == Decimal("2.69") and bar.raw_amount == Decimal("335000.12")
    assert (
        bar.provider_trade_status == "1"
        and bar.provider_pct_chg is not None
        and bar.provider_turn is not None
    )
    assert bar.return_semantics == "BAOSTOCK_PROVIDER_HFQ_NOT_DISTRIBUTION_TOTAL_RETURN"
    assert "qlib_volume_numeric" not in CnCanonicalDailyBar.model_fields


def test_qlib_volume_is_rejected_by_bar_and_requires_post_bar_policy() -> None:
    with pytest.raises(ValidationError):
        CnCanonicalDailyBar.model_validate({**_bar(), "qlib_volume_numeric": "1"})
    view = MarketDataVolumeView(
        market_key="CN",
        listing_sid=_identity().listing_sid,
        session_date=date(2026, 8, 27),
        raw_bar_dataset_ref=_ref("CN", "canonical_daily_bar_dataset", "cn.dataset.daily-bar.v1"),
        qlib_volume_numeric=Decimal("123"),
        volume_normalization_policy_ref=_policy("volume_normalization"),
    )
    assert view.qlib_volume_semantics == "FORMULA_NUMERIC_COORDINATE_NOT_TRADED_SHARES"


def test_bar_rejects_wrong_type_or_cross_market_raw_and_hfq_refs() -> None:
    for field in ("raw_source_snapshot_ref", "provider_hfq_source_snapshot_ref"):
        payload = _bar()
        payload[field] = {"publication_ref": _ref("CN", "calendar", "cn.calendar.xshg.v1")}
        with pytest.raises(ValidationError, match="source_snapshot"):
            CnCanonicalDailyBar.model_validate(payload)
        payload = _bar()
        payload[field] = {"publication_ref": _ref("US", "source_snapshot", "us.source.raw.v1")}
        with pytest.raises(ValidationError, match="cross market"):
            CnCanonicalDailyBar.model_validate(payload)


def test_bar_rejects_missing_listing_calendar_policy_and_cross_market_refs() -> None:
    for field in (
        "listing_sid",
        "calendar_ref",
        "cleaning_policy_ref",
        "adjustment_policy_ref",
        "raw_source_snapshot_ref",
        "provider_hfq_source_snapshot_ref",
    ):
        payload = _bar()
        payload.pop(field)
        with pytest.raises(ValidationError):
            CnCanonicalDailyBar.model_validate(payload)
    payload = _bar()
    payload["calendar_ref"] = _calendar("US", "xnys")
    with pytest.raises(ValidationError, match="cross market"):
        CnCanonicalDailyBar.model_validate(payload)


def test_status_has_complete_limit_facts_and_lossless_taxonomy() -> None:
    status = CnDailyBarStatusSidecar.model_validate(_status())
    assert status.trade_status_source == "baostock.tradestatus"
    assert status.tick_size == Decimal("0.001")
    assert "one_price_limit_up" in json.dumps(CnDailyBarStatusSidecar.model_json_schema())
    canonical = (
        "normal_trade",
        "suspended_full_day",
        "zero_turnover_provider_row",
        "provider_missing",
        "quality_quarantine",
        "not_listed",
        "terminated",
    )
    assert tuple(normalize_cn_observation_status(item) for item in canonical) == canonical
    with pytest.raises(ValueError, match="lossy"):
        normalize_cn_observation_status("unknown")


def test_canonical_contracts_reject_future_execution_fields() -> None:
    for field in ("tradable_next_open", "can_enter", "can_exit", "is_selectable"):
        with pytest.raises(ValidationError):
            CnCanonicalDailyBar.model_validate({**_bar(), field: True})
        with pytest.raises(ValidationError):
            CnDailyBarStatusSidecar.model_validate({**_status(), field: True})


def test_bootstrap_manifest_closes_dag_and_inventory() -> None:
    manifest = BootstrapManifest.model_validate(_manifest_payload())
    assert manifest.market_key == "CN" and manifest.import_mode == "bootstrap_research_candidate"


def test_bootstrap_rejects_cross_market_child_and_dependency() -> None:
    payload = _manifest_payload()
    payload["publication_entries"] = (
        PublicationEntry(
            publication_ref=_ref("US", "asset_registry", "us.registry.etf.v1"),
            artifact_keys=("cn.artifact.registry",),
        ),
    )
    with pytest.raises(ValidationError, match="cross market"):
        BootstrapManifest.model_validate(payload)
    payload = _manifest_payload()
    entries = list(payload["publication_entries"])
    entries[1] = PublicationEntry(
        publication_ref=entries[1].publication_ref,
        dependencies=(_ref("US", "asset_registry", "us.registry.etf.v1").coordinate,),
        artifact_keys=entries[1].artifact_keys,
    )
    payload["publication_entries"] = tuple(entries)
    with pytest.raises(ValidationError, match="cross market"):
        BootstrapManifest.model_validate(payload)


def test_bootstrap_rejects_duplicate_coordinate_and_unlisted_or_unused_artifact() -> None:
    payload = _manifest_payload()
    entries = list(payload["publication_entries"])
    entries.append(entries[0])
    payload["publication_entries"] = tuple(entries)
    with pytest.raises(ValidationError, match="duplicate publication"):
        BootstrapManifest.model_validate(payload)
    payload = _manifest_payload()
    entries = list(payload["publication_entries"])
    entries[0] = PublicationEntry(
        publication_ref=entries[0].publication_ref, artifact_keys=("cn.artifact.missing",)
    )
    payload["publication_entries"] = tuple(entries)
    with pytest.raises(ValidationError, match="unlisted artifact"):
        BootstrapManifest.model_validate(payload)
    payload = _manifest_payload()
    payload["artifact_inventory"] = ArtifactInventory(
        entries=(*payload["artifact_inventory"].entries, _artifact("cn.artifact.unused", SHA_C))
    )
    with pytest.raises(ValidationError, match="exactly equal|unreferenced"):
        BootstrapManifest.model_validate(payload)


def test_bootstrap_rejects_dag_cycle_and_wrong_ref_types() -> None:
    payload = _manifest_payload()
    entries = list(payload["publication_entries"])
    entries[0] = PublicationEntry(
        publication_ref=entries[0].publication_ref,
        dependencies=(entries[1].publication_ref.coordinate,),
        artifact_keys=entries[0].artifact_keys,
    )
    payload["publication_entries"] = tuple(entries)
    with pytest.raises(ValidationError, match="cycle"):
        BootstrapManifest.model_validate(payload)


def test_artifact_paths_reject_windows_uri_traversal_unicode_and_duplicate_partition() -> None:
    base = _artifact("cn.artifact.safe")
    for bad in (
        "c:/bars/a.parquet",
        "../bars/a.parquet",
        "bars\\a.parquet",
        "https://x/a",
        "数据/a.parquet",
    ):
        with pytest.raises(ValidationError):
            ArtifactInventoryEntry.model_validate(
                {**base.model_dump(mode="json"), "relative_path": bad}
            )
    with pytest.raises(ValidationError, match="duplicate partition"):
        ArtifactInventory(
            entries=(
                base,
                ArtifactInventoryEntry.model_validate(
                    {
                        **base.model_dump(mode="json"),
                        "artifact_key": "cn.artifact.other",
                        "relative_path": "quality/other.json",
                    }
                ),
            )
        )


def test_import_ledger_is_separate_ordered_and_research_activation_is_manual() -> None:
    manifest_ref = _ref("CN", "bootstrap_manifest", "cn.bootstrap.aetf00.v1")
    received = ImportLedgerEvent(
        sequence=1,
        state="received",
        occurred_at=datetime(2026, 8, 28, tzinfo=UTC),
        actor_key="houniao_cn_ingestor",
        evidence_hash=SHA_A,
    )
    assert (
        ImportLedger(manifest_ref=manifest_ref, events=(received,)).events[-1].state == "received"
    )
    skipped = ImportLedgerEvent(
        sequence=2,
        state="hash_validated",
        occurred_at=datetime(2026, 8, 28, tzinfo=UTC),
        actor_key="houniao_cn_ingestor",
        evidence_hash=SHA_B,
    )
    with pytest.raises(ValidationError, match="skip"):
        ImportLedger(manifest_ref=manifest_ref, events=(received, skipped))
    states = (
        "received",
        "schema_validated",
        "hash_validated",
        "identity_resolved",
        "lineage_closed",
        "staged_in_cn_landing",
        "quality_assessed",
        "research_activated",
    )
    events = tuple(
        ImportLedgerEvent.model_validate(
            {
                "sequence": index,
                "state": state,
                "occurred_at": datetime(2026, 8, 28, tzinfo=UTC),
                "actor_key": "houniao_publisher",
                "evidence_hash": SHA_A,
            }
        )
        for index, state in enumerate(states, 1)
    )
    with pytest.raises(ValidationError, match="manual approval"):
        ImportLedger(manifest_ref=manifest_ref, events=events)


def test_source_snapshot_failed_empty_or_unlicensed_cannot_be_canonical_input() -> None:
    identity = _identity()
    payload = {
        "publication_ref": _ref("CN", "source_snapshot", "cn.baostock.510050.raw.v1"),
        "provider": "baostock",
        "provider_library_version": "0.8.9",
        "provider_api_version": "python-api-v1",
        "endpoint": "query_history_k_data_plus",
        "mic": "XSHG",
        "local_code": "510050",
        "provider_symbol": "sh.510050",
        "request_params": {"adjustflag": "3"},
        "requested_fields": ("date", "code", "open", "close"),
        "security_sid": identity.security_sid,
        "listing_sid": identity.listing_sid,
        "security_key": identity.security_key,
        "start_date": date(2026, 1, 1),
        "end_date": date(2026, 1, 31),
        "adjustflag": "3",
        "requested_at": datetime(2026, 2, 1, tzinfo=UTC),
        "fetched_at": datetime(2026, 2, 1, tzinfo=UTC),
        "as_of": datetime(2026, 1, 31, tzinfo=UTC),
        "received_at": datetime(2026, 2, 1, tzinfo=UTC),
        "available_at": datetime(2026, 2, 1, tzinfo=UTC),
        "provider_version": "0.8.9",
        "return_code": "0",
        "return_message": "success",
        "row_count": 0,
        "byte_count": 0,
        "page_count": 1,
        "retry_count": 0,
        "payload": _artifact("cn.artifact.snapshot").object_ref,
        "parser_version": "v1",
        "attempt_number": 1,
        "usage_classification": "personal_research_local_storage_review_required",
        "license_evidence_ref": "baostock-license-review-v1",
        "personal_research_allowed": True,
        "local_persistence_allowed": True,
        "redistribution_allowed": False,
    }
    snapshot = SourceSnapshot.model_validate(payload)
    with pytest.raises(ValueError, match="Failed, empty, or unlicensed"):
        snapshot.canonical_ref()
    eligible = SourceSnapshot.model_validate({**payload, "row_count": 20, "byte_count": 100})
    assert eligible.canonical_ref().publication_ref == eligible.publication_ref
    payload = _manifest_payload()
    payload["market_contract_ref"] = _ref("CN", "calendar", "cn.calendar.xshg.v1")
    with pytest.raises(ValidationError, match="market_contract"):
        BootstrapManifest.model_validate(payload)


def test_market_scoped_objects_forbid_mixed_universe_experiment_product() -> None:
    us = MarketScopedObjectRef(
        market_key="US", object_kind="experiment", object_key="us.experiment.same"
    )
    cn = MarketScopedObjectRef(market_key="CN", object_kind="product", object_key="cn.product.same")
    with pytest.raises(ValueError, match="cross-market"):
        assert_single_market((us, cn))


def test_contract_bundle_and_successor_evidence_match_exact_hash() -> None:
    bundle = build_wp0_contract_bundle()
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    assert contract["bundle_hash"] == sha256_hexdigest(bundle)
    assert contract["model_schema_hashes"] == bundle["model_schema_hashes"]
    assert contract["status"] == "READY_FOR_INDEPENDENT_REVIEW"
    assert evidence["contract_hash"] == sha256_hexdigest(bundle)
    assert evidence["status"] == "READY_FOR_INDEPENDENT_REVIEW"
    assert evidence["supersedes"]["status"] == "BLOCKED/SUPERSEDED"


def test_protected_us_parity_files_are_unchanged() -> None:
    evidence = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    protected = {
        **evidence["us_parity_files"],
        **evidence["protected_config_files"],
    }
    for relative, expected in protected.items():
        assert hashlib.sha256((ROOT / relative).read_bytes()).hexdigest() == expected


def test_wp0_package_is_inert_without_database_network_or_runtime_imports() -> None:
    combined = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROOT / "src/style_rotation/multi_market").glob("*.py"))
    )
    forbidden = (
        "import sqlalchemy",
        "from sqlalchemy",
        "import psycopg",
        "from psycopg",
        "import httpx",
        "import requests",
        "import yfinance",
        "import baostock",
        "style_rotation.api",
        "style_rotation.runtime",
        "create_engine",
        "database_url",
    )
    assert all(token not in combined.lower() for token in forbidden)
