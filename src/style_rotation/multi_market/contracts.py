from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest

type MarketKey = Literal["US", "CN"]
type MarketPlane = Literal["research", "product", "active_channel", "export"]
type MarketObjectKind = Literal["universe", "experiment", "result", "product"]
type PublicationType = Literal[
    "asset_registry",
    "calendar",
    "universe",
    "source_snapshot",
    "raw_daily_bar_dataset",
    "canonical_daily_bar_dataset",
    "daily_bar_status_dataset",
    "market_contract",
    "settlement_policy",
    "tick_lot_policy",
    "price_limit_policy",
    "corporate_action_policy",
    "adjustment_policy",
    "provider_policy",
    "cleaning_policy",
    "execution_policy",
    "cost_policy",
    "status_policy",
    "valuation_policy",
    "benchmark_policy",
    "eligibility_policy",
    "volume_normalization_policy",
    "quality_report",
    "waiver",
    "bootstrap_manifest",
    "research_activation",
    "factor_dataset",
    "label_dataset",
    "model",
    "prediction_dataset",
    "target_portfolio",
    "backtest",
    "experiment_run",
    "experiment_result",
    "product",
    "channel_activation",
]
type PolicyKind = Literal[
    "settlement",
    "tick_lot",
    "price_limit",
    "corporate_action",
    "adjustment",
    "provider",
    "cleaning",
    "execution",
    "cost",
    "status",
    "valuation",
    "benchmark",
    "eligibility",
    "volume_normalization",
]
type CnObservationStatus = Literal[
    "normal_trade",
    "suspended_full_day",
    "zero_turnover_provider_row",
    "provider_missing",
    "quality_quarantine",
    "not_listed",
    "terminated",
]

SHA256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_KEY_PATTERN = r"^[a-z][a-z0-9._:-]+$"
_IDENTITY_COMPONENT_PATTERN = r"^[a-z0-9][a-z0-9._:/-]+$"
IDENTITY_DELIMITER = "\x1f"
SECURITY_NAMESPACE_UUID = uuid.UUID("62130f32-a451-5e58-b0a3-e1715f91f115")
LISTING_NAMESPACE_UUID = uuid.UUID("5bfc040f-a018-520b-9b75-7a693e78b088")
CANONICAL_JSON_CONTRACT = {
    "serializer": "canonical-json-v2",
    "encoding": "UTF-8",
    "unicode": "NFC",
    "object_keys": "lexicographic",
    "whitespace": "none",
    "market_key_casing": "UPPERCASE_US_CN",
    "business_key_casing": "lowercase_no_alias_normalization",
    "coordinate_hash_domain": "mbl.publication-coordinate.v1",
    "reference_hash_domain": "mbl.publication-ref.v1",
}


class StrictContract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PublicationCoordinate(StrictContract):
    schema_version: Literal["v0.23.publication_coordinate.v1"] = "v0.23.publication_coordinate.v1"
    authority: Literal["migratory-bird"] = "migratory-bird"
    market_key: MarketKey
    publication_type: PublicationType
    publication_key: str = Field(pattern=_KEY_PATTERN)
    contract_version: Literal["v0.23.multi-market-data-plane.v1.1"] = (
        "v0.23.multi-market-data-plane.v1.1"
    )
    version_number: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_namespace(self) -> Self:
        if not self.publication_key.startswith(f"{self.market_key.lower()}."):
            raise ValueError("Publication key must use the exact market namespace")
        return self

    @property
    def identity(self) -> dict[str, object]:
        return self.model_dump(mode="json")

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest({"hash_domain": "mbl.publication-coordinate.v1", **self.identity})

    @property
    def canonical_uri(self) -> str:
        return (
            f"mbl://publication/{self.authority}/{self.market_key}/"
            f"{self.publication_type}/{self.publication_key}/"
            f"{self.contract_version}/v{self.version_number}"
        )


class PublicationRef(StrictContract):
    schema_version: Literal["v0.23.publication_ref.v1.1"] = "v0.23.publication_ref.v1.1"
    coordinate: PublicationCoordinate
    semantic_fingerprint: SHA256
    content_hash: SHA256

    @property
    def market_key(self) -> MarketKey:
        return self.coordinate.market_key

    @property
    def publication_type(self) -> PublicationType:
        return self.coordinate.publication_type

    @property
    def business_identity(self) -> dict[str, object]:
        return self.model_dump(mode="json")

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest({"hash_domain": "mbl.publication-ref.v1", **self.business_identity})

    @property
    def canonical_uri(self) -> str:
        return (
            f"{self.coordinate.canonical_uri}?semantic={self.semantic_fingerprint}"
            f"&content={self.content_hash}"
        )


class CalendarRef(StrictContract):
    schema_version: Literal["v0.23.calendar_ref.v1"] = "v0.23.calendar_ref.v1"
    publication_ref: PublicationRef

    @model_validator(mode="after")
    def validate_type(self) -> Self:
        if self.publication_ref.publication_type != "calendar":
            raise ValueError("CalendarRef requires publication_type=calendar")
        return self

    @property
    def market_key(self) -> MarketKey:
        return self.publication_ref.market_key


_POLICY_TYPES: dict[PolicyKind, PublicationType] = {
    "settlement": "settlement_policy",
    "tick_lot": "tick_lot_policy",
    "price_limit": "price_limit_policy",
    "adjustment": "adjustment_policy",
    "corporate_action": "corporate_action_policy",
    "provider": "provider_policy",
    "cleaning": "cleaning_policy",
    "execution": "execution_policy",
    "cost": "cost_policy",
    "status": "status_policy",
    "volume_normalization": "volume_normalization_policy",
    "valuation": "valuation_policy",
    "benchmark": "benchmark_policy",
    "eligibility": "eligibility_policy",
}


class PolicyRef(StrictContract):
    schema_version: Literal["v0.23.policy_ref.v1"] = "v0.23.policy_ref.v1"
    policy_kind: PolicyKind
    publication_ref: PublicationRef

    @model_validator(mode="after")
    def validate_type(self) -> Self:
        expected = _POLICY_TYPES[self.policy_kind]
        if self.publication_ref.publication_type != expected:
            raise ValueError(f"{self.policy_kind} PolicyRef requires {expected}")
        return self

    @property
    def market_key(self) -> MarketKey:
        return self.publication_ref.market_key


class MarketProfile(StrictContract):
    """Stable market semantics only; lifecycle and deployment are separate."""

    schema_version: Literal["v0.23.market_profile.v1.1"] = "v0.23.market_profile.v1.1"
    market_key: MarketKey
    market_scope_key: Literal["us", "cn"]
    venue_mics: tuple[Literal["XNYS", "XNAS", "ARCX", "XSHG", "XSHE"], ...]
    currency: Literal["USD", "CNY"]
    timezone: Literal["America/New_York", "Asia/Shanghai"]
    calendar_refs: tuple[CalendarRef, ...] = Field(min_length=1)
    settlement_policy_ref: PolicyRef
    tick_lot_policy_ref: PolicyRef
    price_limit_policy_ref: PolicyRef
    corporate_action_policy_ref: PolicyRef
    adjustment_policy_ref: PolicyRef
    provider_policy_ref: PolicyRef
    cleaning_policy_ref: PolicyRef
    status_policy_ref: PolicyRef
    execution_policy_ref: PolicyRef
    cost_policy_ref: PolicyRef
    valuation_policy_ref: PolicyRef
    benchmark_policy_ref: PolicyRef
    eligibility_policy_ref: PolicyRef

    @model_validator(mode="after")
    def validate_frozen_profile(self) -> Self:
        if any(
            ref.publication_ref.market_key != self.market_key for ref in self.calendar_refs
        ) or any(ref.publication_ref.market_key != self.market_key for ref in self.policy_refs):
            raise ValueError("MarketProfile refs must all belong to its exact market")
        expected = (
            ("us", "USD", "America/New_York", ("XNYS", "XNAS", "ARCX"))
            if self.market_key == "US"
            else ("cn", "CNY", "Asia/Shanghai", ("XSHG", "XSHE"))
        )
        if (self.market_scope_key, self.currency, self.timezone, self.venue_mics) != expected:
            raise ValueError(f"{self.market_key} MarketProfile semantic combination is invalid")
        expected_calendars = {"xnys"} if self.market_key == "US" else {"xshg", "xshe"}
        actual_calendars = {
            item.publication_ref.coordinate.publication_key.split(".")[-2]
            for item in self.calendar_refs
        }
        if actual_calendars != expected_calendars:
            raise ValueError("MarketProfile calendar set is invalid")
        return self

    @property
    def policy_refs(self) -> tuple[PolicyRef, ...]:
        return (
            self.settlement_policy_ref,
            self.tick_lot_policy_ref,
            self.price_limit_policy_ref,
            self.adjustment_policy_ref,
            self.corporate_action_policy_ref,
            self.provider_policy_ref,
            self.cleaning_policy_ref,
            self.status_policy_ref,
            self.execution_policy_ref,
            self.cost_policy_ref,
            self.valuation_policy_ref,
            self.benchmark_policy_ref,
            self.eligibility_policy_ref,
        )

    @property
    def semantic_identity(self) -> dict[str, object]:
        return self.model_dump(mode="json")

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.semantic_identity)


class DataPlaneLifecycle(StrictContract):
    schema_version: Literal["v0.23.data_plane_lifecycle.v1"] = "v0.23.data_plane_lifecycle.v1"
    market_key: MarketKey
    state: Literal["contract_only", "landing", "research_active", "product_active"]
    allowed_planes: frozenset[MarketPlane]
    product_worker_enabled: bool

    @model_validator(mode="after")
    def validate_cn_wp0(self) -> Self:
        if self.market_key == "CN" and (
            self.state != "contract_only"
            or self.allowed_planes != frozenset({"research"})
            or self.product_worker_enabled
        ):
            raise ValueError("WP0 CN lifecycle must remain contract-only Research")
        return self


class ArtifactObjectRef(StrictContract):
    schema_version: Literal["v0.23.artifact_object_ref.v1.1"] = "v0.23.artifact_object_ref.v1.1"
    store_authority: Literal["mbl-local-v1"]
    media_type: Literal[
        "application/vnd.apache.parquet", "application/json", "application/octet-stream"
    ]
    content_hash: SHA256
    byte_size: int = Field(ge=1)
    storage_uri: str

    @model_validator(mode="after")
    def validate_content_addressed_uri(self) -> Self:
        prefix = f"payload-object://sha256/{self.content_hash}."
        if not self.storage_uri.startswith(prefix):
            raise ValueError("Artifact URI must be content-addressed by content_hash")
        suffix = self.storage_uri.removeprefix(prefix)
        if not suffix or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789._-" for c in suffix):
            raise ValueError("Artifact URI has an invalid extension")
        return self


class AssetRegistryRef(StrictContract):
    schema_version: Literal["v0.23.asset_registry_ref.v1"] = "v0.23.asset_registry_ref.v1"
    publication_ref: PublicationRef

    @model_validator(mode="after")
    def validate_type(self) -> Self:
        if self.publication_ref.publication_type != "asset_registry":
            raise ValueError("AssetRegistryRef requires publication_type=asset_registry")
        return self

    @property
    def market_key(self) -> MarketKey:
        return self.publication_ref.market_key


class SecurityIdentity(StrictContract):
    schema_version: Literal["v0.23.security_identity.v1"] = "v0.23.security_identity.v1"
    market_key: MarketKey
    economic_security_source_key: str = Field(pattern=_IDENTITY_COMPONENT_PATTERN)
    security_sid: uuid.UUID
    identity_source_basis: Literal["official_exchange_asset_master_snapshot_required"] = (
        "official_exchange_asset_master_snapshot_required"
    )

    @property
    def preimage(self) -> str:
        return IDENTITY_DELIMITER.join(
            ("mbl.security.v1", self.market_key, self.economic_security_source_key)
        )

    @model_validator(mode="after")
    def validate_sid(self) -> Self:
        if self.security_sid != uuid.uuid5(SECURITY_NAMESPACE_UUID, self.preimage):
            raise ValueError("Security SID does not match frozen v1.1 preimage")
        return self


class ListingIdentity(StrictContract):
    schema_version: Literal["v0.23.listing_identity.v1"] = "v0.23.listing_identity.v1"
    market_key: MarketKey
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    mic: Literal["XNYS", "XNAS", "ARCX", "XSHG", "XSHE"]
    first_listed_date: date
    listing_occurrence_key: str = Field(pattern=_IDENTITY_COMPONENT_PATTERN)

    @property
    def preimage(self) -> str:
        return IDENTITY_DELIMITER.join(
            (
                "mbl.listing.v1",
                str(self.security_sid),
                self.mic,
                self.first_listed_date.isoformat(),
                self.listing_occurrence_key,
            )
        )

    @model_validator(mode="after")
    def validate_sid(self) -> Self:
        if self.listing_sid != uuid.uuid5(LISTING_NAMESPACE_UUID, self.preimage):
            raise ValueError("Listing SID does not match frozen v1.1 occurrence preimage")
        return self


class CodeAliasInterval(StrictContract):
    schema_version: Literal["v0.23.code_alias_interval.v1"] = "v0.23.code_alias_interval.v1"
    market_key: MarketKey
    listing_sid: uuid.UUID
    mic: Literal["XNYS", "XNAS", "ARCX", "XSHG", "XSHE"]
    alias_type: Literal["exchange_code", "provider_symbol"]
    alias_value: str = Field(pattern=r"^[A-Za-z0-9._-]+$")
    valid_from: date
    valid_to: date | None = None
    known_at: datetime
    source_ref: AssetRegistryRef

    @model_validator(mode="after")
    def validate_interval(self) -> Self:
        if self.source_ref.market_key != self.market_key:
            raise ValueError("Code alias source cannot cross market")
        if self.known_at.tzinfo is None or self.known_at.utcoffset() is None:
            raise ValueError("Code alias known_at must be timezone-aware")
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("Code alias interval is invalid")
        return self


class SecurityListingIdentity(StrictContract):
    schema_version: Literal["v0.23.security_listing_identity.v1.1"] = (
        "v0.23.security_listing_identity.v1.1"
    )
    market_key: MarketKey
    security_key: str = Field(pattern=r"^(us|cn):[a-z0-9]+:[a-z0-9._-]+$")
    listing_key: str = Field(pattern=r"^(us|cn):[a-z0-9]+:[a-z0-9._-]+:primary$")
    economic_security_source_key: str = Field(pattern=_IDENTITY_COMPONENT_PATTERN)
    listing_occurrence_key: str = Field(pattern=_IDENTITY_COMPONENT_PATTERN)
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    mic: Literal["XNYS", "XNAS", "ARCX", "XSHG", "XSHE"]
    local_code: str = Field(pattern=r"^[A-Za-z0-9._-]+$")
    first_listed_date: date
    valid_from: date
    valid_to: date | None = None
    identity_source_basis: Literal["official_exchange_asset_master_snapshot_required"] = (
        "official_exchange_asset_master_snapshot_required"
    )
    currency: Literal["USD", "CNY"]
    timezone: Literal["America/New_York", "Asia/Shanghai"]
    calendar_key: Literal["XNYS", "XSHG", "XSHE"]
    deployment_scope: Literal["research_only", "existing_us_compatibility"]

    @property
    def security_preimage(self) -> str:
        return IDENTITY_DELIMITER.join(
            ("mbl.security.v1", self.market_key, self.economic_security_source_key)
        )

    @property
    def listing_preimage(self) -> str:
        return IDENTITY_DELIMITER.join(
            (
                "mbl.listing.v1",
                str(self.security_sid),
                self.mic,
                self.first_listed_date.isoformat(),
                self.listing_occurrence_key,
            )
        )

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        namespace = self.market_key.lower()
        if not self.security_key.startswith(f"{namespace}:"):
            raise ValueError("Security key is not namespaced to market_key")
        if self.listing_key != f"{self.security_key}:primary":
            raise ValueError("Listing key must derive from exact security key")
        if self.security_sid != uuid.uuid5(SECURITY_NAMESPACE_UUID, self.security_preimage):
            raise ValueError("Security SID does not match frozen v1.1 preimage")
        if self.listing_sid != uuid.uuid5(LISTING_NAMESPACE_UUID, self.listing_preimage):
            raise ValueError("Listing SID does not match frozen v1.1 occurrence preimage")
        if self.valid_from < self.first_listed_date or (
            self.valid_to is not None and self.valid_to < self.valid_from
        ):
            raise ValueError("Listing validity interval is invalid")
        venue = self.security_key.split(":")[1].upper()
        if self.market_key == "CN":
            if venue not in {"XSHG", "XSHE"} or (
                self.mic,
                self.currency,
                self.timezone,
                self.calendar_key,
                self.deployment_scope,
            ) != (venue, "CNY", "Asia/Shanghai", venue, "research_only"):
                raise ValueError("CN identity has a cross-market semantic combination")
        elif venue not in {"XNYS", "XNAS", "ARCX"} or (
            self.mic,
            self.currency,
            self.timezone,
            self.calendar_key,
            self.deployment_scope,
        ) != (venue, "USD", "America/New_York", "XNYS", "existing_us_compatibility"):
            raise ValueError("US identity has a cross-market semantic combination")
        return self


class SourceSnapshotRef(StrictContract):
    schema_version: Literal["v0.23.source_snapshot_ref.v1.1"] = "v0.23.source_snapshot_ref.v1.1"
    publication_ref: PublicationRef
    adjustflag: Literal["1", "2", "3"]
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    eligibility: Literal["canonical_input_eligible"] = "canonical_input_eligible"

    @model_validator(mode="after")
    def validate_type(self) -> Self:
        if self.publication_ref.publication_type != "source_snapshot":
            raise ValueError("SourceSnapshotRef requires publication_type=source_snapshot")
        return self

    @property
    def market_key(self) -> MarketKey:
        return self.publication_ref.market_key


class SourceSnapshot(StrictContract):
    schema_version: Literal["v0.23.source_snapshot.v1"] = "v0.23.source_snapshot.v1"
    publication_ref: PublicationRef
    provider: Literal["baostock"]
    provider_library_version: str
    provider_api_version: str
    endpoint: str = Field(min_length=1)
    mic: Literal["XSHG", "XSHE"]
    local_code: str = Field(pattern=r"^[0-9]{6}$")
    provider_symbol: str = Field(pattern=r"^(sh|sz)\.[0-9]{6}$")
    request_params: dict[str, str]
    requested_fields: tuple[str, ...] = Field(min_length=1)
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    security_key: str = Field(pattern=r"^cn:(xshg|xshe):[0-9]{6}$")
    start_date: date
    end_date: date
    adjustflag: Literal["1", "2", "3"]
    frequency: Literal["d"] = "d"
    requested_at: datetime
    fetched_at: datetime
    as_of: datetime
    received_at: datetime
    available_at: datetime
    provider_version: str
    return_code: str
    return_message: str
    row_count: int = Field(ge=0)
    byte_count: int = Field(ge=0)
    page_count: int = Field(ge=0)
    retry_count: int = Field(ge=0)
    payload: ArtifactObjectRef
    parser_version: str
    attempt_number: int = Field(ge=1)
    previous_snapshot_ref: SourceSnapshotRef | None = None
    usage_classification: Literal["personal_research_local_storage_review_required"]
    license_evidence_ref: str = Field(min_length=1)
    personal_research_allowed: bool
    local_persistence_allowed: bool
    redistribution_allowed: bool

    @model_validator(mode="after")
    def validate_snapshot(self) -> Self:
        if (
            self.publication_ref.market_key != "CN"
            or self.publication_ref.publication_type != "source_snapshot"
        ):
            raise ValueError("Baostock SourceSnapshot requires a CN source_snapshot ref")
        if len(set(self.requested_fields)) != len(self.requested_fields):
            raise ValueError("requested_fields must be unique and ordered")
        venue_prefix = {"XSHG": "sh", "XSHE": "sz"}[self.mic]
        if self.provider_symbol != f"{venue_prefix}.{self.local_code}":
            raise ValueError("SourceSnapshot MIC/provider_symbol identity is inconsistent")
        if self.security_key != f"cn:{self.mic.lower()}:{self.local_code}":
            raise ValueError("SourceSnapshot MIC/local_code/security_key identity is inconsistent")
        expected_request = {
            "code": self.provider_symbol,
            "fields": ",".join(self.requested_fields),
            "start_date": self.start_date.isoformat(),
            "end_date": self.end_date.isoformat(),
            "frequency": self.frequency,
            "adjustflag": self.adjustflag,
        }
        if self.request_params != expected_request:
            raise ValueError("SourceSnapshot request_params do not exactly match structured fields")
        if self.start_date > self.end_date:
            raise ValueError("SourceSnapshot date range is invalid")
        if any(
            value.tzinfo is None or value.utcoffset() is None
            for value in (
                self.requested_at,
                self.fetched_at,
                self.as_of,
                self.received_at,
                self.available_at,
            )
        ):
            raise ValueError("SourceSnapshot timestamps must be timezone-aware")
        if (
            not (self.requested_at <= self.fetched_at <= self.received_at <= self.available_at)
            or self.as_of > self.available_at
        ):
            raise ValueError("SourceSnapshot timestamp ordering is invalid")
        if self.byte_count != self.payload.byte_size:
            raise ValueError("SourceSnapshot byte_count must equal payload.byte_size")
        if self.previous_snapshot_ref and self.previous_snapshot_ref.market_key != "CN":
            raise ValueError("SourceSnapshot predecessor cannot cross market")
        return self

    @property
    def canonical_input_eligible(self) -> bool:
        return (
            self.return_code == "0"
            and self.row_count > 0
            and self.byte_count > 0
            and self.personal_research_allowed
            and self.local_persistence_allowed
        )

    def canonical_ref(self) -> SourceSnapshotRef:
        if not self.canonical_input_eligible:
            raise ValueError(
                "Failed, empty, or unlicensed SourceSnapshot cannot be canonical input"
            )
        return SourceSnapshotRef(
            publication_ref=self.publication_ref,
            adjustflag=self.adjustflag,
            security_sid=self.security_sid,
            listing_sid=self.listing_sid,
        )


class CnCanonicalDailyBar(StrictContract):
    schema_version: Literal["v0.23.cn_canonical_daily_bar.v1.1"] = (
        "v0.23.cn_canonical_daily_bar.v1.1"
    )
    market_key: Literal["CN"] = "CN"
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    session_date: date
    currency: Literal["CNY"] = "CNY"
    raw_open: Decimal | None
    raw_high: Decimal | None
    raw_low: Decimal | None
    raw_close: Decimal | None
    raw_preclose: Decimal | None
    raw_volume: Decimal | None
    raw_amount: Decimal | None
    raw_price_unit: Literal["CNY_PER_FUND_SHARE"]
    raw_volume_unit: Literal["BAOSTOCK_PROVIDER_NATIVE_DECLARED_UNITS"]
    raw_amount_unit: Literal["CNY_PROVIDER_NATIVE"]
    provider_trade_status: Literal["0", "1"] | None
    provider_pct_chg: Decimal | None
    provider_turn: Decimal | None
    provider_hfq_open: Decimal | None
    provider_hfq_high: Decimal | None
    provider_hfq_low: Decimal | None
    provider_hfq_close: Decimal | None
    provider_hfq_preclose: Decimal | None
    adjustment_factor: Decimal | None
    return_semantics: Literal["BAOSTOCK_PROVIDER_HFQ_NOT_DISTRIBUTION_TOTAL_RETURN"] = (
        "BAOSTOCK_PROVIDER_HFQ_NOT_DISTRIBUTION_TOTAL_RETURN"
    )
    available_at: datetime
    raw_source_snapshot_ref: SourceSnapshotRef
    provider_hfq_source_snapshot_ref: SourceSnapshotRef
    calendar_ref: CalendarRef
    cleaning_policy_ref: PolicyRef
    adjustment_policy_ref: PolicyRef
    row_fingerprint: SHA256

    @model_validator(mode="after")
    def validate_facts(self) -> Self:
        if self.available_at.tzinfo is None or self.available_at.utcoffset() is None:
            raise ValueError("CN bar available_at must be timezone-aware")
        refs = (
            self.raw_source_snapshot_ref,
            self.provider_hfq_source_snapshot_ref,
            self.calendar_ref,
            self.cleaning_policy_ref,
            self.adjustment_policy_ref,
        )
        if any(ref.market_key != "CN" for ref in refs):
            raise ValueError("CN bar lineage cannot cross market")
        if self.raw_source_snapshot_ref.adjustflag != "3":
            raise ValueError("CN raw bar source requires adjustflag=3")
        if self.provider_hfq_source_snapshot_ref.adjustflag != "1":
            raise ValueError("CN provider-HFQ source requires adjustflag=1")
        if (
            self.raw_source_snapshot_ref.publication_ref.fingerprint
            == self.provider_hfq_source_snapshot_ref.publication_ref.fingerprint
        ):
            raise ValueError("CN raw and provider-HFQ sources require distinct exact refs")
        for source_ref in (
            self.raw_source_snapshot_ref,
            self.provider_hfq_source_snapshot_ref,
        ):
            if (
                source_ref.security_sid != self.security_sid
                or source_ref.listing_sid != self.listing_sid
            ):
                raise ValueError("CN bar source SID does not match bar identity")
        if (
            self.cleaning_policy_ref.policy_kind != "cleaning"
            or self.adjustment_policy_ref.policy_kind != "adjustment"
        ):
            raise ValueError("CN bar policy lineage has the wrong type")
        prices = (self.raw_open, self.raw_high, self.raw_low, self.raw_close, self.raw_preclose)
        if any(value is not None and value <= 0 for value in prices):
            raise ValueError("CN raw prices must be positive when present")
        if any(value is not None and value < 0 for value in (self.raw_volume, self.raw_amount)):
            raise ValueError("CN volume/amount coordinates cannot be negative")
        if all(value is not None for value in prices[:4]):
            assert self.raw_open is not None and self.raw_high is not None
            assert self.raw_low is not None and self.raw_close is not None
            if self.raw_high < max(
                self.raw_open, self.raw_low, self.raw_close
            ) or self.raw_low > min(self.raw_open, self.raw_high, self.raw_close):
                raise ValueError("CN raw OHLC envelope is invalid")
        return self

    @property
    def fact_key(self) -> tuple[uuid.UUID, date]:
        return (self.listing_sid, self.session_date)


class MarketDataVolumeView(StrictContract):
    schema_version: Literal["v0.23.market_data_volume_view.v1"] = "v0.23.market_data_volume_view.v1"
    market_key: MarketKey
    listing_sid: uuid.UUID
    session_date: date
    raw_bar_dataset_ref: PublicationRef
    qlib_volume_numeric: Decimal
    qlib_volume_semantics: Literal["FORMULA_NUMERIC_COORDINATE_NOT_TRADED_SHARES"] = (
        "FORMULA_NUMERIC_COORDINATE_NOT_TRADED_SHARES"
    )
    volume_normalization_policy_ref: PolicyRef

    @model_validator(mode="after")
    def validate_lineage(self) -> Self:
        if self.raw_bar_dataset_ref.publication_type != "canonical_daily_bar_dataset":
            raise ValueError("Volume view requires a canonical daily-bar dataset")
        if self.volume_normalization_policy_ref.policy_kind != "volume_normalization":
            raise ValueError("Volume view requires VolumeNormalizationPolicyRef")
        if (
            self.raw_bar_dataset_ref.market_key != self.market_key
            or self.volume_normalization_policy_ref.market_key != self.market_key
        ):
            raise ValueError("Volume view lineage cannot cross market")
        return self


class CnDailyBarStatusSidecar(StrictContract):
    schema_version: Literal["v0.23.cn_daily_bar_status_sidecar.v1.1"] = (
        "v0.23.cn_daily_bar_status_sidecar.v1.1"
    )
    market_key: Literal["CN"] = "CN"
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    session_date: date
    listing_status: Literal["active", "not_listed", "terminated"]
    observation_status: CnObservationStatus
    trade_status_source: Literal["baostock.tradestatus"]
    provider_trade_status: Literal["0", "1"] | None
    limit_observation: Literal[
        "normal",
        "at_limit_up",
        "at_limit_down",
        "one_price_limit_up",
        "one_price_limit_down",
        "unknown",
        "not_applicable",
    ]
    raw_reference_close: Decimal | None
    raw_limit_up: Decimal | None
    raw_limit_down: Decimal | None
    tick_size: Decimal
    price_limit_rule_version: str
    is_st: bool | None
    available_at: datetime
    raw_source_snapshot_ref: SourceSnapshotRef
    asset_registry_ref: AssetRegistryRef
    calendar_ref: CalendarRef
    cleaning_policy_ref: PolicyRef
    status_policy_ref: PolicyRef
    price_limit_policy_ref: PolicyRef
    reason_codes: tuple[str, ...] = ()
    row_fingerprint: SHA256

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        if self.available_at.tzinfo is None or self.available_at.utcoffset() is None:
            raise ValueError("CN status available_at must be timezone-aware")
        refs = (
            self.raw_source_snapshot_ref,
            self.asset_registry_ref,
            self.calendar_ref,
            self.cleaning_policy_ref,
            self.status_policy_ref,
            self.price_limit_policy_ref,
        )
        if any(ref.market_key != "CN" for ref in refs):
            raise ValueError("CN status lineage cannot cross market")
        if (
            self.cleaning_policy_ref.policy_kind != "cleaning"
            or self.status_policy_ref.policy_kind != "status"
            or self.price_limit_policy_ref.policy_kind != "price_limit"
        ):
            raise ValueError("CN status policy lineage has the wrong type")
        if self.tick_size <= 0:
            raise ValueError("tick_size must be positive")
        if (self.listing_status == "not_listed") != (self.observation_status == "not_listed"):
            raise ValueError("not_listed listing and observation statuses must match")
        if (self.listing_status == "terminated") != (self.observation_status == "terminated"):
            raise ValueError("terminated listing and observation statuses must match")
        if self.listing_status == "active" and self.observation_status in {
            "not_listed",
            "terminated",
        }:
            raise ValueError("active listing cannot have a non-listed observation")
        if self.observation_status in {"provider_missing", "not_listed", "terminated"} and (
            self.provider_trade_status == "1"
        ):
            raise ValueError("Missing or non-listed observation cannot be a normal provider trade")
        if self.observation_status == "suspended_full_day" and self.provider_trade_status != "0":
            raise ValueError("Suspended provider row requires tradestatus=0")
        if (
            self.observation_status in {"normal_trade", "zero_turnover_provider_row"}
            and self.provider_trade_status != "1"
        ):
            raise ValueError("Trading provider row requires tradestatus=1")
        if (
            self.observation_status in {"not_listed", "terminated"}
            and self.limit_observation != "not_applicable"
        ):
            raise ValueError("Non-listed session cannot have a price-limit observation")
        if (
            self.observation_status in {"provider_missing", "quality_quarantine"}
            and not self.reason_codes
        ):
            raise ValueError("Missing/quarantined status requires a reason code")
        if self.limit_observation in {
            "at_limit_up",
            "at_limit_down",
            "one_price_limit_up",
            "one_price_limit_down",
        }:
            limit_facts = (self.raw_reference_close, self.raw_limit_up, self.raw_limit_down)
            if any(value is None or value <= 0 for value in limit_facts):
                raise ValueError("Price-limit observation requires positive reference/limit facts")
            assert self.raw_reference_close is not None
            assert self.raw_limit_up is not None
            assert self.raw_limit_down is not None
            if not self.raw_limit_down <= self.raw_reference_close <= self.raw_limit_up:
                raise ValueError("Price-limit facts are inverted")
        return self

    @property
    def fact_key(self) -> tuple[uuid.UUID, date]:
        return (self.listing_sid, self.session_date)


class CoverageSummary(StrictContract):
    start_date: date
    end_date: date
    listing_count: int = Field(ge=1)
    bar_row_count: int = Field(ge=0)
    status_row_count: int = Field(ge=0)
    last_complete_session: date


class QualitySummary(StrictContract):
    qa_suite_version: str
    gate_status: Literal["PASS", "QA_BLOCKED"]
    finding_codes: tuple[str, ...] = ()


class KnownLimitation(StrictContract):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9_]+$")
    severity: Literal["NOTE", "MINOR", "MAJOR", "BLOCKER"]
    description: str = Field(min_length=1)


class ArtifactInventoryEntry(StrictContract):
    artifact_key: str = Field(pattern=_KEY_PATTERN)
    relative_path: str = Field(pattern=r"^[a-z0-9][a-z0-9._/-]+$")
    partition_key: str = Field(pattern=_KEY_PATTERN)
    object_ref: ArtifactObjectRef
    role: Literal["raw", "canonical_bar", "status", "quality", "manifest"]
    row_count: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        parts = self.relative_path.split("/")
        if any(part in {"", ".", ".."} for part in parts) or ":" in self.relative_path:
            raise ValueError("Artifact path must be normalized lowercase POSIX-relative")
        return self


class ArtifactInventory(StrictContract):
    entries: tuple[ArtifactInventoryEntry, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_unique(self) -> Self:
        keys = [entry.artifact_key for entry in self.entries]
        if len(keys) != len(set(keys)):
            raise ValueError("Artifact inventory contains a duplicate artifact key")
        paths = [entry.relative_path for entry in self.entries]
        if len(paths) != len(set(paths)):
            raise ValueError("Artifact inventory contains a duplicate path")
        partitions = [entry.partition_key for entry in self.entries]
        if len(partitions) != len(set(partitions)):
            raise ValueError("Artifact inventory contains a duplicate partition")
        return self


class PublicationEntry(StrictContract):
    publication_ref: PublicationRef
    dependencies: tuple[PublicationCoordinate, ...] = ()
    artifact_keys: tuple[str, ...] = ()


class BootstrapManifest(StrictContract):
    schema_version: Literal["v0.23.bootstrap_manifest.v1"] = "v0.23.bootstrap_manifest.v1"
    publication_ref: PublicationRef
    producer: Literal["houniao"]
    producer_task: str
    producer_version: str
    software_version: str
    producer_git_commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    contract_hash: SHA256
    market_key: Literal["CN"] = "CN"
    target_profile: Literal["cn_landing"] = "cn_landing"
    created_at: datetime
    market_contract_ref: PublicationRef
    external_refs: tuple[PublicationRef, ...] = ()
    policy_refs: tuple[PolicyRef, ...] = Field(min_length=1)
    publication_entries: tuple[PublicationEntry, ...] = Field(min_length=1)
    artifact_inventory: ArtifactInventory
    bundle_file_paths: tuple[str, ...] = Field(min_length=1)
    coverage: CoverageSummary
    quality: QualitySummary
    waiver_refs: tuple[PublicationRef, ...] = ()
    known_limitations: tuple[KnownLimitation, ...] = ()
    activation_candidate_refs: tuple[PublicationRef, ...] = ()
    import_mode: Literal["bootstrap_research_candidate"]

    @model_validator(mode="after")
    def validate_closed_bundle(self) -> Self:
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise ValueError("Bootstrap manifest created_at must be timezone-aware")
        if (
            self.publication_ref.publication_type != "bootstrap_manifest"
            or self.publication_ref.market_key != "CN"
        ):
            raise ValueError("Bootstrap root must be a CN bootstrap_manifest ref")
        if (
            self.market_contract_ref.publication_type != "market_contract"
            or self.market_contract_ref.market_key != "CN"
        ):
            raise ValueError("Bootstrap requires an exact CN market_contract ref")
        refs = [entry.publication_ref for entry in self.publication_entries]
        if any(
            ref.market_key != "CN"
            for ref in (
                *refs,
                *self.external_refs,
                *self.waiver_refs,
                *self.activation_candidate_refs,
            )
        ):
            raise ValueError("Bootstrap child refs cannot cross market")
        if any(ref.publication_type != "waiver" for ref in self.waiver_refs):
            raise ValueError("Bootstrap waiver_refs require publication_type=waiver")
        if self.quality.gate_status == "QA_BLOCKED" and self.waiver_refs:
            raise ValueError("A hard quality blocker cannot be waived")
        if self.quality.gate_status != "PASS" and self.activation_candidate_refs:
            raise ValueError("Blocked manifest cannot nominate Research activation")
        if any(ref.market_key != "CN" for ref in self.external_refs) or any(
            ref.market_key != "CN" for ref in self.policy_refs
        ):
            raise ValueError("Bootstrap external/policy refs cannot cross market")
        if any(
            ref.publication_type != "research_activation" for ref in self.activation_candidate_refs
        ):
            raise ValueError("Activation candidates must be Research activation refs")
        all_exact_refs = (
            self.publication_ref,
            self.market_contract_ref,
            *self.external_refs,
            *(policy.publication_ref for policy in self.policy_refs),
            *refs,
            *self.waiver_refs,
            *self.activation_candidate_refs,
        )
        exact_by_coordinate: dict[str, str] = {}
        for ref in all_exact_refs:
            coordinate = ref.coordinate.fingerprint
            previous = exact_by_coordinate.setdefault(coordinate, ref.fingerprint)
            if previous != ref.fingerprint:
                raise ValueError("Bootstrap coordinate has conflicting exact refs/hashes")
        coordinates = [ref.coordinate.fingerprint for ref in refs]
        if len(coordinates) != len(set(coordinates)):
            raise ValueError("Bootstrap contains duplicate publication coordinates")
        known = set(coordinates)
        graph: dict[str, tuple[str, ...]] = {}
        used_artifacts: set[str] = set()
        inventory_keys = {entry.artifact_key for entry in self.artifact_inventory.entries}
        inventory_paths = {entry.relative_path for entry in self.artifact_inventory.entries}
        if (
            len(self.bundle_file_paths) != len(set(self.bundle_file_paths))
            or set(self.bundle_file_paths) != inventory_paths
        ):
            raise ValueError("Actual bundle file set must exactly equal ArtifactInventory paths")
        for entry in self.publication_entries:
            node = entry.publication_ref.coordinate.fingerprint
            deps = tuple(dependency.fingerprint for dependency in entry.dependencies)
            if any(dependency.market_key != "CN" for dependency in entry.dependencies):
                raise ValueError("Bootstrap dependency cannot cross market")
            if any(dep not in known for dep in deps):
                raise ValueError("Bootstrap dependency DAG is not closed")
            if len(entry.artifact_keys) != len(set(entry.artifact_keys)):
                raise ValueError("PublicationEntry repeats an artifact")
            if any(key not in inventory_keys for key in entry.artifact_keys):
                raise ValueError("PublicationEntry references an unlisted artifact")
            graph[node] = deps
            used_artifacts.update(entry.artifact_keys)
        if used_artifacts != inventory_keys:
            raise ValueError("Artifact inventory contains an unreferenced artifact")
        _assert_acyclic(graph)
        return self


class ImportLedgerEvent(StrictContract):
    sequence: int = Field(ge=1)
    state: Literal[
        "received",
        "schema_validated",
        "hash_validated",
        "identity_resolved",
        "lineage_closed",
        "staged_in_cn_landing",
        "quality_assessed",
        "research_activated",
    ]
    occurred_at: datetime
    actor_key: str = Field(pattern=r"^[a-z][a-z0-9_.-]+$")
    evidence_hash: SHA256
    manual_approval_ref: str | None = None


class ImportLedger(StrictContract):
    schema_version: Literal["v0.23.import_ledger.v1"] = "v0.23.import_ledger.v1"
    manifest_ref: PublicationRef
    events: tuple[ImportLedgerEvent, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_append_only_progression(self) -> Self:
        if self.manifest_ref.publication_type != "bootstrap_manifest":
            raise ValueError("ImportLedger requires a BootstrapManifest ref")
        order = (
            "received",
            "schema_validated",
            "hash_validated",
            "identity_resolved",
            "lineage_closed",
            "staged_in_cn_landing",
            "quality_assessed",
            "research_activated",
        )
        if tuple(event.sequence for event in self.events) != tuple(range(1, len(self.events) + 1)):
            raise ValueError("ImportLedger sequence must be append-only contiguous")
        if tuple(event.state for event in self.events) != order[: len(self.events)]:
            raise ValueError("ImportLedger cannot skip or reorder states")
        for event in self.events:
            if event.occurred_at.tzinfo is None or event.occurred_at.utcoffset() is None:
                raise ValueError("ImportLedger timestamps must be timezone-aware")
        final = self.events[-1]
        if final.state == "research_activated" and not final.manual_approval_ref:
            raise ValueError("Research activation requires explicit manual approval")
        return self


class MarketScopedObjectRef(StrictContract):
    schema_version: Literal["v0.23.market_scoped_object_ref.v1.1"] = (
        "v0.23.market_scoped_object_ref.v1.1"
    )
    market_key: MarketKey
    object_kind: MarketObjectKind
    object_key: str = Field(pattern=_KEY_PATTERN)

    @model_validator(mode="after")
    def validate_namespace(self) -> Self:
        if not self.object_key.startswith(f"{self.market_key.lower()}."):
            raise ValueError("Market-scoped object key uses wrong market namespace")
        return self


def _assert_acyclic(graph: dict[str, tuple[str, ...]]) -> None:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str) -> None:
        if node in visiting:
            raise ValueError("Bootstrap dependency DAG contains a cycle")
        if node in visited:
            return
        visiting.add(node)
        for child in graph[node]:
            visit(child)
        visiting.remove(node)
        visited.add(node)

    for node in graph:
        visit(node)


def assert_single_market(
    refs: Iterable[PublicationRef | MarketScopedObjectRef],
    *,
    expected_market: MarketKey | None = None,
) -> MarketKey:
    items = tuple(refs)
    if not items:
        raise ValueError("A market-scoped closure cannot be empty")
    markets = {item.market_key for item in items}
    if len(markets) != 1:
        raise ValueError("v1 forbids cross-market Universe, Experiment, Result, or Product")
    market = next(iter(markets))
    if expected_market is not None and market != expected_market:
        raise ValueError("Market-scoped closure does not match expected market")
    return market


def build_cn_etf_identity(
    *,
    mic: Literal["XSHG", "XSHE"],
    local_code: str,
    first_listed_date: date,
    economic_security_source_key: str,
    listing_occurrence_key: str,
    valid_from: date | None = None,
    valid_to: date | None = None,
) -> SecurityListingIdentity:
    code = local_code.strip().lower()
    if len(code) != 6 or not code.isdigit():
        raise ValueError("CN ETF local code must contain exactly six digits")
    security_key = f"cn:{mic.lower()}:{code}"
    security_preimage = IDENTITY_DELIMITER.join(
        ("mbl.security.v1", "CN", economic_security_source_key)
    )
    security_sid = uuid.uuid5(SECURITY_NAMESPACE_UUID, security_preimage)
    listing_preimage = IDENTITY_DELIMITER.join(
        (
            "mbl.listing.v1",
            str(security_sid),
            mic,
            first_listed_date.isoformat(),
            listing_occurrence_key,
        )
    )
    return SecurityListingIdentity(
        market_key="CN",
        security_key=security_key,
        listing_key=f"{security_key}:primary",
        economic_security_source_key=economic_security_source_key,
        listing_occurrence_key=listing_occurrence_key,
        security_sid=security_sid,
        listing_sid=uuid.uuid5(LISTING_NAMESPACE_UUID, listing_preimage),
        mic=mic,
        local_code=code,
        first_listed_date=first_listed_date,
        valid_from=valid_from or first_listed_date,
        valid_to=valid_to,
        currency="CNY",
        timezone="Asia/Shanghai",
        calendar_key=mic,
        deployment_scope="research_only",
    )


def normalize_cn_observation_status(value: str) -> CnObservationStatus:
    aliases: dict[str, CnObservationStatus] = {
        "normal_trade": "normal_trade",
        "traded": "normal_trade",
        "suspended_full_day": "suspended_full_day",
        "suspended": "suspended_full_day",
        "zero_turnover_provider_row": "zero_turnover_provider_row",
        "provider_missing": "provider_missing",
        "source_missing": "provider_missing",
        "quality_quarantine": "quality_quarantine",
        "not_listed": "not_listed",
        "pre_listing": "not_listed",
        "terminated": "terminated",
        "post_delisting": "terminated",
    }
    try:
        return aliases[value]
    except KeyError as error:
        raise ValueError(f"Unknown or lossy CN observation status: {value}") from error
