from __future__ import annotations

from datetime import date

from pydantic import BaseModel

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.multi_market.contracts import (
    CANONICAL_JSON_CONTRACT,
    IDENTITY_DELIMITER,
    LISTING_NAMESPACE_UUID,
    SECURITY_NAMESPACE_UUID,
    ArtifactInventory,
    ArtifactInventoryEntry,
    ArtifactObjectRef,
    BootstrapManifest,
    CalendarRef,
    CnCanonicalDailyBar,
    CnDailyBarStatusSidecar,
    CodeAliasInterval,
    CoverageSummary,
    DataPlaneLifecycle,
    ImportLedger,
    ImportLedgerEvent,
    KnownLimitation,
    ListingIdentity,
    MarketDataVolumeView,
    MarketKey,
    MarketProfile,
    MarketScopedObjectRef,
    PolicyRef,
    PublicationCoordinate,
    PublicationEntry,
    PublicationRef,
    PublicationType,
    QualitySummary,
    SecurityIdentity,
    SecurityListingIdentity,
    SourceSnapshot,
    SourceSnapshotRef,
    build_cn_etf_identity,
)

SHA_A = "a" * 64
SHA_B = "b" * 64


def publication_ref(
    market: MarketKey,
    publication_type: PublicationType,
    key: str,
    *,
    version: int = 1,
    semantic: str = SHA_A,
    content: str = SHA_B,
) -> PublicationRef:
    return PublicationRef(
        coordinate=PublicationCoordinate(
            market_key=market,
            publication_type=publication_type,
            publication_key=key,
            version_number=version,
        ),
        semantic_fingerprint=semantic,
        content_hash=content,
    )


def _calendar(market: MarketKey, mic: str) -> CalendarRef:
    return CalendarRef(
        publication_ref=publication_ref(
            market, "calendar", f"{market.lower()}.calendar.{mic.lower()}.v1"
        )
    )


def _policy(market: MarketKey, kind: str) -> PolicyRef:
    type_by_kind: dict[str, PublicationType] = {
        "settlement": "settlement_policy",
        "tick_lot": "tick_lot_policy",
        "price_limit": "price_limit_policy",
        "corporate_action": "corporate_action_policy",
        "adjustment": "adjustment_policy",
        "provider": "provider_policy",
        "cleaning": "cleaning_policy",
        "execution": "execution_policy",
        "cost": "cost_policy",
        "status": "status_policy",
        "valuation": "valuation_policy",
        "benchmark": "benchmark_policy",
        "eligibility": "eligibility_policy",
        "volume_normalization": "volume_normalization_policy",
    }
    return PolicyRef.model_validate(
        {
            "policy_kind": kind,
            "publication_ref": publication_ref(
                market,
                type_by_kind[kind],
                f"{market.lower()}.policy.{kind}.v1",
            ),
        }
    )


def us_market_profile() -> MarketProfile:
    return MarketProfile(
        market_key="US",
        market_scope_key="us",
        venue_mics=("XNYS", "XNAS", "ARCX"),
        currency="USD",
        timezone="America/New_York",
        calendar_refs=(_calendar("US", "XNYS"),),
        settlement_policy_ref=_policy("US", "settlement"),
        tick_lot_policy_ref=_policy("US", "tick_lot"),
        price_limit_policy_ref=_policy("US", "price_limit"),
        corporate_action_policy_ref=_policy("US", "corporate_action"),
        adjustment_policy_ref=_policy("US", "adjustment"),
        provider_policy_ref=_policy("US", "provider"),
        cleaning_policy_ref=_policy("US", "cleaning"),
        status_policy_ref=_policy("US", "status"),
        execution_policy_ref=_policy("US", "execution"),
        cost_policy_ref=_policy("US", "cost"),
        valuation_policy_ref=_policy("US", "valuation"),
        benchmark_policy_ref=_policy("US", "benchmark"),
        eligibility_policy_ref=_policy("US", "eligibility"),
    )


def cn_market_profile() -> MarketProfile:
    return MarketProfile(
        market_key="CN",
        market_scope_key="cn",
        venue_mics=("XSHG", "XSHE"),
        currency="CNY",
        timezone="Asia/Shanghai",
        calendar_refs=(_calendar("CN", "XSHG"), _calendar("CN", "XSHE")),
        settlement_policy_ref=_policy("CN", "settlement"),
        tick_lot_policy_ref=_policy("CN", "tick_lot"),
        price_limit_policy_ref=_policy("CN", "price_limit"),
        corporate_action_policy_ref=_policy("CN", "corporate_action"),
        adjustment_policy_ref=_policy("CN", "adjustment"),
        provider_policy_ref=_policy("CN", "provider"),
        cleaning_policy_ref=_policy("CN", "cleaning"),
        status_policy_ref=_policy("CN", "status"),
        execution_policy_ref=_policy("CN", "execution"),
        cost_policy_ref=_policy("CN", "cost"),
        valuation_policy_ref=_policy("CN", "valuation"),
        benchmark_policy_ref=_policy("CN", "benchmark"),
        eligibility_policy_ref=_policy("CN", "eligibility"),
    )


def build_wp0_contract_bundle() -> dict[str, object]:
    """Canonical v0.23.2 review candidate. This is contract data, never runtime wiring."""
    models: tuple[type[BaseModel], ...] = (
        PublicationCoordinate,
        PublicationRef,
        CalendarRef,
        PolicyRef,
        MarketProfile,
        DataPlaneLifecycle,
        ArtifactObjectRef,
        SecurityIdentity,
        ListingIdentity,
        CodeAliasInterval,
        SecurityListingIdentity,
        SourceSnapshotRef,
        SourceSnapshot,
        CnCanonicalDailyBar,
        MarketDataVolumeView,
        CnDailyBarStatusSidecar,
        CoverageSummary,
        QualitySummary,
        KnownLimitation,
        ArtifactInventoryEntry,
        ArtifactInventory,
        PublicationEntry,
        BootstrapManifest,
        ImportLedgerEvent,
        ImportLedger,
        MarketScopedObjectRef,
    )
    identity = build_cn_etf_identity(
        mic="XSHG",
        local_code="510050",
        first_listed_date=date(2005, 2, 23),
        economic_security_source_key="cn:fund-master:sse:510050:2005-02-23",
        listing_occurrence_key="cn:xshg:510050:occurrence:2005-02-23",
    )
    profiles = {"US": us_market_profile(), "CN": cn_market_profile()}
    return {
        "schema_version": "v0.23.multi_market_contract_bundle.v1.2",
        "rfc_version": "v0.23.multi-market-data-plane.v1.1",
        "status": "READY_FOR_INDEPENDENT_REVIEW",
        "supersedes": {
            "contract_hash": "453bfd4c36adef02f1230c1a4085aa52d21eada07ff99554281e9b4fe5ec9a3b",
            "status": "BLOCKED/SUPERSEDED",
            "historical_blocked_contract_hashes": [
                "e45f964539d465b4e63a481aabc69b14c3c05b83f9d9d9b5eaf03dda360c1b93"
            ],
        },
        "canonicalization": CANONICAL_JSON_CONTRACT,
        "identity_contract": {
            "security_namespace_uuid": str(SECURITY_NAMESPACE_UUID),
            "listing_namespace_uuid": str(LISTING_NAMESPACE_UUID),
            "preimage_encoding": "UTF-8",
            "preimage_delimiter": "U+001F",
            "security_preimage": "mbl.security.v1<US>market_key<US>economic_security_source_key",
            "listing_preimage": (
                "mbl.listing.v1<US>security_sid<US>MIC<US>"
                "first_listed_date_iso<US>listing_occurrence_key"
            ),
            "runtime_delimiter_matches": IDENTITY_DELIMITER == "\x1f",
        },
        "model_schema_hashes": {
            model.__name__: sha256_hexdigest(model.model_json_schema()) for model in models
        },
        "market_profiles": {
            key: {
                "fingerprint": profile.fingerprint,
                "market_key": profile.market_key,
                "market_scope_key": profile.market_scope_key,
                "venue_mics": list(profile.venue_mics),
                "currency": profile.currency,
                "timezone": profile.timezone,
                "calendar_ref_uris": [
                    item.publication_ref.canonical_uri for item in profile.calendar_refs
                ],
                "policy_ref_uris": [
                    item.publication_ref.canonical_uri for item in profile.policy_refs
                ],
            }
            for key, profile in profiles.items()
        },
        "cn_lifecycle": DataPlaneLifecycle(
            market_key="CN",
            state="contract_only",
            allowed_planes=frozenset({"research"}),
            product_worker_enabled=False,
        ).model_dump(mode="json"),
        "aetf00_identity_fixture": identity.model_dump(mode="json"),
        "fact_primary_key": ["listing_sid", "session_date"],
        "publication_context": "bootstrap_manifest_and_exact_publication_ref_closure",
        "hfq_return_semantics": "BAOSTOCK_PROVIDER_HFQ_NOT_DISTRIBUTION_TOTAL_RETURN",
        "stage_mapping": {
            "CN0": ["WP0", "WP1", "WP2"],
            "CN1/G1": ["WP3"],
            "CN2/G2-G4": ["WP4", "MANDATORY_STOP_AFTER_DATA_QA"],
            "CN3/G5-G10+MB1/G11": ["WP5"],
            "Promotion/G12": ["WP6", "SEPARATE_MANUAL_APPROVAL"],
        },
        "actor_boundary": {
            "authority": "houniao",
            "etf_task": "contract_review_and_reporting_only_no_database_writes",
            "future_cn_ingestor": "raw_staging_import_ledger_only",
            "future_publisher": "append_only_research_after_QA",
            "product_worker": "CN_FORBIDDEN_UNTIL_G12",
        },
        "router_scope": (
            "pure_inert_interface_only; real connection ACL availability "
            "and wrong-DSN tests belong to WP2"
        ),
    }
