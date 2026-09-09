"""Descriptive Asset information that never participates in runtime admission.

The execution identity remains ``catalog.security`` plus ``catalog.listing``.
This module publishes optional, user-facing research notes against that stable
identity.  A missing or identity-only note can never block data, Factors, or an
Experiment.
"""

from __future__ import annotations

import csv
import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal, cast

from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert as postgres_insert

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.persistence.v024_schema import V024_METADATA

_INFORMATION = V024_METADATA.tables["catalog.asset_information"]
_SECURITY = V024_METADATA.tables["catalog.security"]
_LISTING = V024_METADATA.tables["catalog.listing"]
_IDENTIFIER = V024_METADATA.tables["catalog.identifier_interval"]

InformationQuality = Literal["curated", "identity_only"]
InformationVersion = Literal["0.24.0"]


@dataclass(frozen=True, slots=True)
class AssetInformation:
    security_sid: uuid.UUID
    information_version: InformationVersion
    information_quality: InformationQuality
    summary_zh: str
    summary_en: str
    research_notes_zh: str
    research_notes_en: str
    classification_document: dict[str, str | bool | int | float | None]
    source_document: tuple[dict[str, str | None], ...]
    information_fingerprint: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AssetInformationIdentity:
    security_sid: uuid.UUID
    security_key: str
    symbol: str
    name: str
    market_key: str
    instrument_family: str


@dataclass(frozen=True, slots=True)
class AssetInformationSeed:
    identity: AssetInformationIdentity
    information_version: InformationVersion
    information_quality: InformationQuality
    summary_zh: str
    summary_en: str
    research_notes_zh: str
    research_notes_en: str
    classification_document: dict[str, str | bool | int | float | None]
    source_document: tuple[dict[str, str | None], ...]
    information_fingerprint: str


@dataclass(frozen=True, slots=True)
class AssetInformationPublication:
    security_count: int
    curated_count: int
    identity_only_count: int


class AssetInformationCatalog:
    """Validated bilingual research notes, deliberately outside the Contract release."""

    def __init__(self, document: dict[str, Any]) -> None:
        if document.get("schema") != "migratory_bird.asset_information.v0.24":
            raise ValueError("Asset information catalog has an unsupported schema")
        if document.get("document_role") != "research_information_not_runtime_contract":
            raise ValueError("Asset information catalog is being used as a runtime Contract")
        policy = document.get("policy")
        if not isinstance(policy, dict) or policy.get("runtime_effect") != "none":
            raise ValueError("Asset information must have no runtime effect")
        information_version = document.get("information_version")
        if information_version != "0.24.0":
            raise ValueError("Asset information version differs from v0.24")
        templates = document.get("templates")
        profiles = document.get("profiles")
        shared_sources = document.get("shared_sources")
        stock_references = document.get("stock_references")
        if not isinstance(templates, dict) or "default" not in templates:
            raise ValueError("Asset information templates are incomplete")
        if (
            not isinstance(profiles, list)
            or not isinstance(shared_sources, dict)
            or not isinstance(stock_references, list)
        ):
            raise ValueError("Asset information profiles or sources are invalid")
        indexed: dict[tuple[str, str], dict[str, Any]] = {}
        for raw in profiles:
            if not isinstance(raw, dict):
                raise ValueError("Asset information profile must be an object")
            key = (str(raw.get("market_key", "")), str(raw.get("symbol", "")).upper())
            if not all(key) or key in indexed:
                raise ValueError("Asset information profile identity is empty or duplicated")
            required_fields = (
                "classification_key",
                "summary_zh",
                "summary_en",
                "research_notes_zh",
                "research_notes_en",
            )
            for field in required_fields:
                if not isinstance(raw.get(field), str) or not str(raw[field]).strip():
                    raise ValueError(f"Asset information profile is missing {field}")
            indexed[key] = raw
        self.information_version: InformationVersion = "0.24.0"
        self.templates = templates
        self.profiles = indexed
        self.shared_sources = shared_sources
        self.stock_reference_definitions = stock_references
        self.stock_profiles: dict[tuple[str, str], dict[str, str]] = {}
        self.stock_sources: dict[tuple[str, str], dict[str, str | None]] = {}

    @classmethod
    def from_path(cls, path: Path) -> AssetInformationCatalog:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Asset information catalog must be a JSON object")
        catalog = cls(raw)
        catalog._load_stock_references(path.parents[2])
        return catalog

    def seed(self, identity: AssetInformationIdentity) -> AssetInformationSeed:
        profile_key = (identity.market_key, _normalize_symbol(identity.symbol))
        profile = self.profiles.get(profile_key)
        stock_profile = self.stock_profiles.get(profile_key)
        shared = self._sources(self.shared_sources.get(identity.market_key, []))
        if profile is None and stock_profile is None:
            template_key = f"{identity.market_key}:{identity.instrument_family}"
            template = self.templates.get(template_key, self.templates["default"])
            if not isinstance(template, dict):
                raise ValueError("Asset information template must be an object")
            replacements = {"name": identity.name, "symbol": identity.symbol}
            summary_zh = str(template["summary_zh"]).format(**replacements)
            summary_en = str(template["summary_en"]).format(**replacements)
            research_notes_zh = str(template["research_notes_zh"]).format(**replacements)
            research_notes_en = str(template["research_notes_en"]).format(**replacements)
            classification_key = "identity_only"
            quality: InformationQuality = "identity_only"
            sources = shared
        elif profile is None:
            assert stock_profile is not None
            sector = stock_profile["GICS Sector"]
            sub_industry = stock_profile["GICS Sub-Industry"]
            headquarters = stock_profile["Headquarters Location"]
            summary_zh = (
                f"{identity.name}（{identity.symbol}）是截至 2026-08-24 的标普 500 公司"
                f"说明资料所列美国上市公司；GICS 行业为 {sector}，子行业为 {sub_industry}。"
            )
            summary_en = (
                f"{identity.name} ({identity.symbol}) appears in the S&P 500 company "
                f"reference dated 2026-08-24; its GICS sector is {sector} and its "
                f"sub-industry is {sub_industry}."
            )
            research_notes_zh = (
                f"资料所列总部为 {headquarters}。这是当前时点的公司理解资料，不是历史成分证据，"
                "不会改变候鸟的 PIT 成分、数据质量或实验准入。"
            )
            research_notes_en = (
                f"The reference lists its headquarters as {headquarters}. This is a dated "
                "company-description reference, not historical-membership evidence, and it "
                "never changes PIT membership, data quality, or Experiment admission."
            )
            classification_key = "gics_company_reference"
            quality = "curated"
            sources = (self.stock_sources[profile_key],) + shared
        else:
            assert profile is not None
            summary_zh = str(profile["summary_zh"])
            summary_en = str(profile["summary_en"])
            research_notes_zh = str(profile["research_notes_zh"])
            research_notes_en = str(profile["research_notes_en"])
            classification_key = str(profile["classification_key"])
            quality = "curated"
            sources = self._sources(profile.get("sources", [])) + shared
        classification: dict[str, str | bool | int | float | None] = {
            "classification_key": classification_key,
            "classification_role": "descriptive_only",
        }
        if stock_profile is not None and profile is None:
            classification.update(
                {
                    "gics_sector": stock_profile["GICS Sector"],
                    "gics_sub_industry": stock_profile["GICS Sub-Industry"],
                    "headquarters": stock_profile["Headquarters Location"],
                    "date_added_reference": stock_profile["Date added"],
                    "cik": stock_profile["CIK"],
                    "founded": stock_profile["Founded"],
                    "reference_as_of": "2026-08-24",
                }
            )
        content = {
            "security_sid": identity.security_sid,
            "information_version": self.information_version,
            "information_quality": quality,
            "summary_zh": summary_zh,
            "summary_en": summary_en,
            "research_notes_zh": research_notes_zh,
            "research_notes_en": research_notes_en,
            "classification_document": classification,
            "source_document": sources,
        }
        return AssetInformationSeed(
            identity=identity,
            information_version=self.information_version,
            information_quality=quality,
            summary_zh=summary_zh,
            summary_en=summary_en,
            research_notes_zh=research_notes_zh,
            research_notes_en=research_notes_en,
            classification_document=classification,
            source_document=sources,
            information_fingerprint=sha256_hexdigest(content),
        )

    def _load_stock_references(self, project_root: Path) -> None:
        required_columns = {
            "Symbol",
            "Security",
            "GICS Sector",
            "GICS Sub-Industry",
            "Headquarters Location",
            "Date added",
            "CIK",
            "Founded",
        }
        for definition in self.stock_reference_definitions:
            if not isinstance(definition, dict):
                raise ValueError("Stock reference definition must be an object")
            relative_file = definition.get("file")
            if not isinstance(relative_file, str):
                raise ValueError("Stock reference file is missing")
            path = (project_root / relative_file).resolve()
            if project_root.resolve() not in path.parents:
                raise ValueError("Stock reference points outside the project")
            observed_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            if observed_hash != definition.get("imported_content_sha256"):
                raise ValueError("Stock reference content hash differs")
            market_key = str(definition.get("market_key", ""))
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if reader.fieldnames is None or set(reader.fieldnames) != required_columns:
                    raise ValueError("Stock reference columns differ")
                for row in reader:
                    symbol = _normalize_symbol(row["Symbol"])
                    key = (market_key, symbol)
                    if key in self.stock_profiles:
                        raise ValueError("Stock reference contains a duplicate symbol")
                    self.stock_profiles[key] = dict(row)
                    self.stock_sources[key] = {
                        "source_type": "dated_reference",
                        "label": str(definition.get("source_name", "company reference")),
                        "uri": relative_file.replace("\\", "/"),
                        "as_of": str(definition.get("as_of")),
                    }

    @staticmethod
    def _sources(raw: object) -> tuple[dict[str, str | None], ...]:
        if not isinstance(raw, list):
            raise ValueError("Asset information sources must be an array")
        sources: list[dict[str, str | None]] = []
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("Asset information source must be an object")
            source_type = item.get("source_type")
            label = item.get("label")
            if not isinstance(source_type, str) or not isinstance(label, str):
                raise ValueError("Asset information source requires type and label")
            sources.append(
                {
                    "source_type": source_type,
                    "label": label,
                    "uri": str(item["uri"]) if item.get("uri") is not None else None,
                    "as_of": str(item["as_of"]) if item.get("as_of") is not None else None,
                }
            )
        return tuple(sources)


class AssetInformationService:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def get(self, security_sid: uuid.UUID) -> AssetInformation:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(_INFORMATION).where(_INFORMATION.c.security_sid == security_sid)
            ).mappings().one_or_none()
        if row is None:
            raise LookupError("Asset information has not been published")
        classification = dict(row["classification_document"])
        sources = tuple(dict(item) for item in row["source_document"])
        return AssetInformation(
            security_sid=row["security_sid"],
            information_version=cast(InformationVersion, row["information_version"]),
            information_quality=cast(InformationQuality, row["information_quality"]),
            summary_zh=str(row["summary_zh"]),
            summary_en=str(row["summary_en"]),
            research_notes_zh=str(row["research_notes_zh"]),
            research_notes_en=str(row["research_notes_en"]),
            classification_document=classification,
            source_document=sources,
            information_fingerprint=str(row["information_fingerprint"]),
            updated_at=row["updated_at"],
        )

    def publish_complete_catalog(
        self,
        catalog: AssetInformationCatalog,
    ) -> AssetInformationPublication:
        """Upsert one descriptive row for every registered Security identity."""

        with self._engine.begin() as connection:
            securities = tuple(connection.execute(select(_SECURITY)).mappings())
            if not securities:
                raise ValueError("Cannot publish Asset information for an empty catalog")
            listings = tuple(connection.execute(select(_LISTING)).mappings())
            identifiers = tuple(connection.execute(select(_IDENTIFIER)).mappings())
            listing_by_security: dict[uuid.UUID, list[dict[str, Any]]] = {}
            for row in listings:
                listing_by_security.setdefault(row["security_sid"], []).append(dict(row))
            symbols_by_security = _preferred_symbols(identifiers)
            seeds: list[AssetInformationSeed] = []
            for row in securities:
                security_sid = row["security_sid"]
                candidates = listing_by_security.get(security_sid, [])
                if candidates:
                    candidates.sort(
                        key=lambda item: (
                            item["valid_to"] is None,
                            item["valid_to"] or date.min,
                            item["valid_from"] or date.min,
                        ),
                        reverse=True,
                    )
                    market_key = str(candidates[0]["market_key"])
                else:
                    # Historical membership evidence may retain a Security whose
                    # Listing was never resolved well enough to enter an active
                    # Asset Pool.  Preserve an honest identity-only description;
                    # never invent a market coordinate to make documentation pass.
                    market_key = "UNRESOLVED"
                security_key = str(row["security_key"])
                # CN acquisition symbols carry provider prefixes (SH/SZ).
                # The reviewed information catalog is keyed by the canonical
                # six-digit local code stored in the Security key.
                symbol = (
                    _symbol_from_key(security_key)
                    if market_key == "CN"
                    else symbols_by_security.get(security_sid)
                    or _symbol_from_key(security_key)
                )
                identity = AssetInformationIdentity(
                    security_sid=security_sid,
                    security_key=security_key,
                    symbol=symbol,
                    name=str(row["name"]),
                    market_key=market_key,
                    instrument_family=str(row["instrument_family"]),
                )
                seeds.append(catalog.seed(identity))
            now = datetime.now(UTC)
            values = [
                {
                    "security_sid": seed.identity.security_sid,
                    "information_version": seed.information_version,
                    "information_quality": seed.information_quality,
                    "summary_zh": seed.summary_zh,
                    "summary_en": seed.summary_en,
                    "research_notes_zh": seed.research_notes_zh,
                    "research_notes_en": seed.research_notes_en,
                    "classification_document": seed.classification_document,
                    "source_document": list(seed.source_document),
                    "information_fingerprint": seed.information_fingerprint,
                    "updated_at": now,
                }
                for seed in seeds
            ]
            statement = postgres_insert(_INFORMATION).values(values)
            updated_columns = (
                "information_version",
                "information_quality",
                "summary_zh",
                "summary_en",
                "research_notes_zh",
                "research_notes_en",
                "classification_document",
                "source_document",
                "information_fingerprint",
                "updated_at",
            )
            connection.execute(
                statement.on_conflict_do_update(
                    index_elements=[_INFORMATION.c.security_sid],
                    set_={
                        key: getattr(statement.excluded, key)
                        for key in updated_columns
                    },
                    where=(
                        _INFORMATION.c.information_fingerprint
                        != statement.excluded.information_fingerprint
                    ),
                )
            )
        curated = sum(seed.information_quality == "curated" for seed in seeds)
        return AssetInformationPublication(
            security_count=len(seeds),
            curated_count=curated,
            identity_only_count=len(seeds) - curated,
        )


def _symbol_from_key(security_key: str) -> str:
    value = security_key.removeprefix("v024:")
    if value.startswith("cn:"):
        value = value.rsplit(":", 1)[-1]
    if value.startswith("cusip:"):
        return value.upper()
    return value.upper()


def _normalize_symbol(symbol: str) -> str:
    return symbol.strip().upper().replace(".", "-")


def _preferred_symbols(rows: tuple[Any, ...]) -> dict[uuid.UUID, str]:
    priorities = {
        "acquisition_symbol_current": 0,
        "provider_symbol": 1,
        "ticker": 2,
        "market_local_code": 3,
        "acquisition_symbol_hint": 4,
    }
    selected: dict[uuid.UUID, tuple[int, str]] = {}
    for row in rows:
        identifier_type = str(row["identifier_type"])
        priority = priorities.get(identifier_type)
        if priority is None:
            continue
        raw = str(row["identifier_value"])
        value = raw.rsplit(":", 1)[-1].upper()
        current = selected.get(row["security_sid"])
        if current is None or priority < current[0]:
            selected[row["security_sid"]] = (priority, value)
    return {security_sid: item[1] for security_sid, item in selected.items()}


__all__ = [
    "AssetInformation",
    "AssetInformationCatalog",
    "AssetInformationIdentity",
    "AssetInformationPublication",
    "AssetInformationSeed",
    "AssetInformationService",
]
