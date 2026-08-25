from __future__ import annotations

import json
import uuid
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from style_rotation.core.canonical import sha256_hexdigest


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EtfManifestMember(_StrictModel):
    ordinal: int = Field(ge=0)
    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.\-]{0,19}$")
    subtype: Literal[
        "equity_index",
        "equity_active",
        "sector_industry",
        "international_equity",
        "fixed_income",
        "reit",
        "physical_commodity_trust",
        "commodity_futures_pool",
        "currency_etp",
        "digital_asset_etp",
    ]
    research_level: Literal[
        "strategy_ready_standard", "research_ready_special", "catalog_only"
    ]
    catalog_status: Literal["existing_v021_catalog", "v023_addition"]
    identity_status: Literal["existing_verified", "evidence_required"]


class EtfManifest(_StrictModel):
    contract_version: Literal["v0.23.etf_common_manifest.v1"]
    manifest_key: Literal["us_common_etf_research_v1"]
    version_number: Literal[1]
    frozen_on: Literal["2026-08-23"]
    usage_scope: Literal["personal_job_search_internal_research_only"]
    evaluation_start: Literal["2007-01-03"]
    required_consecutive_completed_xnys_sessions: Literal[504]
    legacy_etf_v6_policy: Literal["read_only_preserved"]
    members: tuple[EtfManifestMember, ...] = Field(min_length=80, max_length=100)

    @model_validator(mode="after")
    def validate_members(self) -> EtfManifest:
        ordinals = tuple(item.ordinal for item in self.members)
        if ordinals != tuple(range(len(self.members))):
            raise ValueError("ETF Manifest ordinals must be canonical and contiguous")
        symbols = tuple(item.symbol for item in self.members)
        if len(symbols) != len(set(symbols)):
            raise ValueError("ETF Manifest symbols must be unique")
        for item in self.members:
            special = item.subtype in {
                "physical_commodity_trust",
                "commodity_futures_pool",
                "currency_etp",
                "digital_asset_etp",
            }
            expected = "research_ready_special" if special else "strategy_ready_standard"
            if item.research_level != expected:
                raise ValueError(f"ETF subtype/research level mismatch: {item.symbol}")
            if (item.catalog_status == "v023_addition") != (
                item.identity_status == "evidence_required"
            ):
                raise ValueError(f"ETF catalog/identity status mismatch: {item.symbol}")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


def load_etf_manifest(path: Path) -> EtfManifest:
    return EtfManifest.model_validate_json(path.read_text(encoding="utf-8"))


def canonical_manifest_json(manifest: EtfManifest) -> str:
    return json.dumps(manifest.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))


EXACT_20_SYMBOLS = (
    "SPY", "RSP", "QQQ", "VTI", "IWM", "IWF", "IWD", "IWO", "IWN", "XLK",
    "XLF", "XLV", "XLY", "XLP", "XLI", "XLE", "XLU", "SHY", "IEF", "TLT",
)


class EtfTickerInterval(_StrictModel):
    provider: Literal["yahoo"]
    provider_symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.\-]{0,19}$")
    valid_from: date
    valid_to: date | None


class Exact20EtfMember(_StrictModel):
    ordinal: int = Field(ge=0, le=19)
    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.\-]{0,19}$")
    security_id: uuid.UUID
    security_key: str
    name: str
    subtype: Literal["broad_market", "style", "sector", "treasury"]
    venue_mic: Literal["ARCX", "XNAS"]
    currency: Literal["USD"]
    listing_date: date
    termination_date: date | None
    lifecycle_status: Literal["active"]
    ticker_intervals: tuple[EtfTickerInterval, ...] = Field(min_length=1)
    identity_evidence: tuple[str, ...] = Field(min_length=1)


class Exact20EtfManifest(_StrictModel):
    contract_version: Literal["v0.23.etf_exact20_manifest.v1"]
    manifest_key: Literal["us_etf_exact20_v1"]
    version_number: Literal[1]
    frozen_on: Literal["2026-08-24"]
    catalog_semantics: Literal["formal_exact_universe"]
    legacy_catalog_manifest: Literal["us_common_etf_research_v1"]
    usage_scope: Literal["personal_job_search_internal_research_only"]
    raw_request_start: Literal["1990-01-01"]
    raw_request_end_exclusive: Literal["2026-07-01"]
    evaluation_start: Literal["2007-01-03"]
    evaluation_end: Literal["2026-06-30"]
    warmup_start: Literal["2004-12-31"]
    warmup_end: Literal["2007-01-02"]
    required_consecutive_completed_xnys_sessions: Literal[504]
    members: tuple[Exact20EtfMember, ...] = Field(min_length=20, max_length=20)

    @model_validator(mode="after")
    def validate_exact_members(self) -> Exact20EtfManifest:
        symbols = tuple(member.symbol for member in self.members)
        if symbols != EXACT_20_SYMBOLS:
            raise ValueError("ETF Manifest must preserve the frozen exact-20 order")
        if tuple(member.ordinal for member in self.members) != tuple(range(20)):
            raise ValueError("ETF Manifest ordinals must be canonical and contiguous")
        if len({member.security_id for member in self.members}) != 20:
            raise ValueError("ETF Manifest Security IDs must be unique")
        for member in self.members:
            intervals = member.ticker_intervals
            if intervals[0].valid_from != member.listing_date:
                raise ValueError(f"Ticker interval must start at listing date: {member.symbol}")
            if intervals[-1].valid_to != member.termination_date:
                raise ValueError(f"Ticker interval/lifecycle mismatch: {member.symbol}")
            if any(interval.provider_symbol != member.symbol for interval in intervals):
                raise ValueError(f"Provider symbol mismatch: {member.symbol}")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


def load_exact20_etf_manifest(path: Path) -> Exact20EtfManifest:
    return Exact20EtfManifest.model_validate_json(path.read_text(encoding="utf-8"))
