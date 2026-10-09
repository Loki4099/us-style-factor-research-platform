"""Current S&P 500 production membership and primary-listing evidence.

State Street's daily SPY holdings are the public, reproducible membership
proxy.  Nasdaq Trader's current symbol directories independently supply the
primary exchange assertion.  Neither source is used as historical PIT truth.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from time import sleep
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy import Engine, and_, func, insert, select, text
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.refresh.planning import ProviderRawResponse
from style_rotation.persistence.v024_schema import V024_METADATA

STATE_STREET_SPY_HOLDINGS_URL = (
    "https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-spy.xlsx"
)
NASDAQ_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt"
OTHER_LISTED_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"

_OTHER_EXCHANGE_TO_MIC = {
    "A": "XASE",
    "N": "XNYS",
    "P": "ARCX",
    "V": "IEXG",
    "Z": "BATS",
}
_SUPPORTED_CURRENT_VENUES = frozenset({"XNAS", *_OTHER_EXCHANGE_TO_MIC.values()})
CURRENT_MEMBERSHIP_MAX_AGE_CALENDAR_DAYS = 7
CURRENT_MEMBERSHIP_PARSER_POLICY = "spy-observation-v4-separated-listing-date"
_CUSIP = re.compile(r"^[0-9A-Z]{9}$")
_XLSX_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}

_ARTIFACT = V024_METADATA.tables["lineage.artifact"]
_DEPENDENCY = V024_METADATA.tables["lineage.artifact_dependency"]
_SOURCE = V024_METADATA.tables["data.source_snapshot"]
_SECURITY = V024_METADATA.tables["catalog.security"]
_LISTING = V024_METADATA.tables["catalog.listing"]
_IDENTIFIER = V024_METADATA.tables["catalog.identifier_interval"]
_UNIVERSE = V024_METADATA.tables["catalog.universe_definition"]
_MEMBERSHIP_REVISION = V024_METADATA.tables["data.membership_revision"]
_MEMBERSHIP = V024_METADATA.tables["data.universe_membership_interval"]


@dataclass(frozen=True, slots=True)
class CurrentSp500Constituent:
    source_symbol: str
    yahoo_symbol: str
    name: str
    cusip: str
    currency: str
    weight_percent: float
    shares_held: float
    listing_source: str
    exchange_code: str
    venue_mic: str

    @property
    def source_fingerprint(self) -> str:
        return sha256_hexdigest(asdict(self))


@dataclass(frozen=True, slots=True)
class CurrentSp500Evidence:
    as_of_session: date
    knowledge_cutoff_at: datetime
    state_street_payload_hash: str
    nasdaq_listed_payload_hash: str
    other_listed_payload_hash: str
    constituents: tuple[CurrentSp500Constituent, ...]
    excluded_non_security_rows: tuple[dict[str, str], ...]
    reviewed_symbol_mappings: tuple[dict[str, str], ...] = ()
    listing_observed_session: date | None = None

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(asdict(self))


@dataclass(frozen=True, slots=True)
class CurrentMembershipPublication:
    universe_definition_id: uuid.UUID
    membership_revision_id: uuid.UUID
    content_fingerprint: str
    membership_count: int
    coverage_end: date
    knowledge_cutoff_at: datetime
    reused: bool
    listing_observed_session: date | None = None


class PublicEvidenceUnavailableError(RuntimeError):
    """A required current-membership source remains unavailable after retries."""


def fetch_public_evidence(
    *,
    provider_key: str,
    url: str,
    series_key: str,
    user_agent: str,
    timeout_seconds: int = 60,
) -> ProviderRawResponse:
    """Fetch one exact public payload without transforming its bytes."""

    if not user_agent.strip():
        raise ValueError("public evidence requests require a descriptive User-Agent")
    requested_at = datetime.now(UTC)
    request = Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Accept": "*/*",
        },
    )
    for attempt in range(3):
        try:
            with urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
                payload = response.read()
                fetched_at = datetime.now(UTC)
                metadata: dict[str, object] = {
                    "series_key": series_key,
                    "media_type": response.headers.get_content_type(),
                    "final_url": response.geturl(),
                    "status_code": int(response.status),
                    "headers": {
                        key.lower(): value
                        for key, value in response.headers.items()
                        if key.lower()
                        in {"content-type", "content-length", "etag", "last-modified", "date"}
                    },
                    "provider_key": provider_key,
                }
            break
        except (URLError, TimeoutError, ConnectionError) as error:
            retryable = not isinstance(error, HTTPError) or error.code in {
                408,
                429,
                500,
                502,
                503,
                504,
            }
            if not retryable or attempt == 2:
                raise PublicEvidenceUnavailableError(provider_key) from error
            sleep(2**attempt)
    if not payload:
        raise ValueError(f"{provider_key} returned an empty evidence payload")
    return ProviderRawResponse(
        payload=payload,
        requested_at=requested_at,
        fetched_at=fetched_at,
        as_of_at=fetched_at,
        response_metadata=metadata,
        parser_version="v0.24-current-membership-evidence-v1",
    )


def parse_current_sp500_evidence(
    state_street_payload: bytes,
    nasdaq_listed_payload: bytes,
    other_listed_payload: bytes,
    *,
    target_session: date,
    knowledge_cutoff_at: datetime,
) -> CurrentSp500Evidence:
    """Cross-resolve every SPY equity holding to one official listing assertion."""

    if knowledge_cutoff_at.tzinfo is None:
        raise ValueError("current membership knowledge cutoff must be timezone-aware")
    as_of, rows = _parse_state_street_rows(state_street_payload)
    if as_of > target_session:
        raise ValueError(
            f"State Street holdings date is after the production target: {as_of} > {target_session}"
        )
    if (target_session - as_of).days > CURRENT_MEMBERSHIP_MAX_AGE_CALENDAR_DAYS:
        raise ValueError(
            "State Street holdings are stale for the production target: "
            f"{as_of} -> {target_session}"
        )
    listings_by_symbol = _parse_listing_directories(
        nasdaq_listed_payload,
        other_listed_payload,
    )
    constituents: list[CurrentSp500Constituent] = []
    excluded: list[dict[str, str]] = []
    unresolved: list[str] = []
    reviewed_mappings: list[dict[str, str]] = []
    for row in rows:
        name = row.get("Name", "").strip()
        symbol = row.get("Ticker", "").strip().upper()
        if name == "US DOLLAR" and symbol == "-":
            excluded.append({"kind": "cash", "name": name, "symbol": symbol})
            continue
        if name.startswith("CONTRA "):
            excluded.append({"kind": "contra", "name": name, "symbol": symbol})
            continue
        # SPY renamed the former CONTRA HOLOGIC row to TPG INC. This is
        # Hologic's non-tradable acquisition CVR, not TPG's listed equity.
        # Identity is supported by the issuer's acquisition notice and the
        # exact symbol/CUSIP in First Trust's MDEV holdings; retain the receipt.
        if (
            symbol == "2602335D"
            and name == "TPG INC"
            and row.get("Identifier", "").strip().upper() == "436CVR021"
            and as_of >= date(2026, 4, 7)
        ):
            excluded.append(
                {
                    "kind": "non_tradable_cvr",
                    "name": name,
                    "symbol": symbol,
                    "cusip": "436CVR021",
                    "source_url": "https://www.hologic.com/about/press-release/"
                    "blackstone-and-tpg-complete-acquisition-hologic",
                    "identity_source_url": "https://www.ftportfolios.com/Retail/Etf/"
                    "EtfHoldings.aspx?Ticker=MDEV",
                }
            )
            continue
        # A zero-value distribution entitlement before regular-way trading is
        # not evidence that the index added a constituent. This narrow reviewed
        # exception does not discard arbitrary zero-weight equities or assert
        # anything about membership on/after the distribution date.
        if (
            symbol == "VYLR"
            and name == "VYLOR INC"
            and row.get("Identifier", "").strip().upper() == "92892R108"
            and date(2026, 9, 24) <= as_of < date(2026, 10, 1)
            and float(row["Weight"]) == 0.0
            and row.get("Local Currency", "").strip().upper() == "USD"
            and any(
                parent.get("Ticker", "").strip().upper() == "CTVA"
                and parent.get("Identifier", "").strip().upper() == "22052L104"
                and float(parent["Shares Held"]) == float(row["Shares Held"]) > 0
                for parent in rows
            )
        ):
            excluded.append(
                {
                    "kind": "pre_regular_way_distribution_entitlement",
                    "name": name,
                    "symbol": symbol,
                    "cusip": "92892R108",
                    "parent_symbol": "CTVA",
                    "reviewed_source_payload_sha256": (
                        "2b8e8ee000fba0130f1fa735f26035f2306c4c1bae01806feca0193e873d22e9"
                    ),
                    "regular_way_expected_from": "2026-10-01",
                    "source_url": "https://www.sec.gov/Archives/edgar/data/2128626/"
                    "000119312526402928/ck0002128626-20260924.htm",
                    "reason": "zero_value_one_for_one_distribution_before_regular_way",
                }
            )
            continue
        yahoo_symbol = _provider_symbol(symbol)
        # The fund file temporarily uses Bloomberg's placeholder after the
        # September 10 holding-company reorganization. Never infer an alias
        # from a similar name, drop the holding, or apply it before effectiveness.
        if (
            symbol == "2682320D"
            and name == "FALCON TOPCO INC"
            and row.get("Identifier", "").strip().upper() == "30609A109"
            and as_of >= date(2026, 9, 10)
        ):
            yahoo_symbol = "OKE"
            reviewed_mappings.append(
                {
                    "source_symbol": symbol,
                    "cusip": "30609A109",
                    "listed_symbol": "OKE",
                    "effective_from": "2026-09-10",
                    "source_url": "https://www.sec.gov/Archives/edgar/data/1039684/"
                    "000119312526377023/d405989d8k.htm",
                    "completion_source_url": "https://ir.oneok.com/news-and-events/"
                    "press-releases/2026/09-10-2026-211556751",
                    "reason": "one_for_one_holding_company_reorganization_same_trading_symbol",
                }
            )
        matches = listings_by_symbol.get(yahoo_symbol, ())
        if len(matches) != 1:
            unresolved.append(symbol)
            continue
        listing = matches[0]
        venue_mic = listing["venue_mic"]
        if listing["is_etf"] != "N" or venue_mic not in _SUPPORTED_CURRENT_VENUES:
            unresolved.append(
                f"{symbol}:invalid_listing_type_or_venue:{listing['is_etf']}:{venue_mic}"
            )
            continue
        cusip = row.get("Identifier", "").strip().upper()
        currency = row.get("Local Currency", "").strip().upper()
        if not _CUSIP.fullmatch(cusip) or currency != "USD":
            unresolved.append(f"{symbol}:invalid_identity_or_currency")
            continue
        constituents.append(
            CurrentSp500Constituent(
                source_symbol=symbol,
                yahoo_symbol=yahoo_symbol,
                name=name,
                cusip=cusip,
                currency=currency,
                weight_percent=float(row["Weight"]),
                shares_held=float(row["Shares Held"]),
                listing_source=listing["listing_source"],
                exchange_code=listing["exchange_code"],
                venue_mic=venue_mic,
            )
        )
    if unresolved:
        raise ValueError(
            "current S&P 500 evidence contains unresolved securities: "
            + ", ".join(sorted(unresolved))
        )
    ordered = tuple(sorted(constituents, key=lambda item: item.yahoo_symbol))
    if not 500 <= len(ordered) <= 510:
        raise ValueError(
            "current S&P 500 proxy population is outside the index-family safety bound"
        )
    if len({item.yahoo_symbol for item in ordered}) != len(ordered):
        raise ValueError("current S&P 500 evidence contains duplicate provider symbols")
    if len({item.cusip for item in ordered}) != len(ordered):
        raise ValueError("current S&P 500 evidence contains duplicate CUSIPs")
    if {item.venue_mic for item in ordered} - _SUPPORTED_CURRENT_VENUES:
        raise ValueError("current S&P 500 evidence contains an unsupported primary venue")
    return CurrentSp500Evidence(
        as_of_session=as_of,
        knowledge_cutoff_at=knowledge_cutoff_at,
        state_street_payload_hash=hashlib.sha256(state_street_payload).hexdigest(),
        nasdaq_listed_payload_hash=hashlib.sha256(nasdaq_listed_payload).hexdigest(),
        other_listed_payload_hash=hashlib.sha256(other_listed_payload).hexdigest(),
        constituents=ordered,
        excluded_non_security_rows=tuple(excluded),
        reviewed_symbol_mappings=tuple(reviewed_mappings),
        listing_observed_session=listing_directory_session(
            nasdaq_listed_payload, other_listed_payload
        ),
    )


class CurrentSp500MembershipRepository:
    """Publish current membership, stable identities and exact evidence lineage."""

    universe_key = "sp500_current_production"

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def ensure_scope_artifact(
        self,
        *,
        target_session: date,
        requested_at: datetime,
    ) -> tuple[uuid.UUID, uuid.UUID]:
        if requested_at.tzinfo is None:
            raise ValueError("membership evidence request time must be timezone-aware")
        document = {
            "schema_version": "v0.24.current_membership_refresh_plan.v2",
            "universe_key": self.universe_key,
            "target_session": target_session,
            "membership_source": STATE_STREET_SPY_HOLDINGS_URL,
            "listing_sources": [NASDAQ_LISTED_URL, OTHER_LISTED_URL],
            "membership_semantics": "current_public_proxy_not_historical_pit",
        }
        fingerprint = sha256_hexdigest(document)
        artifact_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:artifact:current-membership-plan:{fingerprint}",
        )
        evidence_run_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:current-membership-evidence:{fingerprint}",
        )
        with self._engine.begin() as connection:
            if (
                connection.scalar(
                    select(_ARTIFACT.c.artifact_id).where(_ARTIFACT.c.artifact_id == artifact_id)
                )
                is None
            ):
                connection.execute(
                    insert(_ARTIFACT).values(
                        artifact_id=artifact_id,
                        artifact_type="current_membership_refresh_plan",
                        artifact_key=f"{self.universe_key}:{target_session}",
                        semantic_fingerprint=fingerprint,
                        content_hash=fingerprint,
                        storage_uri=None,
                        metadata_document=_json_document(document),
                        published_at=requested_at,
                    )
                )
        return artifact_id, evidence_run_id

    def find(
        self, target_session: date, *, require_current_policy: bool = False
    ) -> CurrentMembershipPublication | None:
        universe_definition_id = _current_universe_definition_id(self.universe_key)
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    select(
                        _UNIVERSE.c.universe_definition_id,
                        _MEMBERSHIP_REVISION.c.membership_revision_id,
                        _MEMBERSHIP_REVISION.c.content_fingerprint,
                        _MEMBERSHIP_REVISION.c.coverage_end,
                        _MEMBERSHIP_REVISION.c.knowledge_cutoff_at,
                        _MEMBERSHIP_REVISION.c.disclosure_document,
                    )
                    .select_from(
                        _UNIVERSE.join(
                            _MEMBERSHIP_REVISION,
                            _MEMBERSHIP_REVISION.c.universe_definition_id
                            == _UNIVERSE.c.universe_definition_id,
                        )
                    )
                    .where(
                        and_(
                            _UNIVERSE.c.universe_definition_id == universe_definition_id,
                            (
                                _MEMBERSHIP_REVISION.c.disclosure_document["parser_policy"].astext
                                == CURRENT_MEMBERSHIP_PARSER_POLICY
                                if require_current_policy
                                else True
                            ),
                            _MEMBERSHIP_REVISION.c.coverage_end <= target_session,
                            _MEMBERSHIP_REVISION.c.coverage_end
                            >= target_session
                            - timedelta(days=CURRENT_MEMBERSHIP_MAX_AGE_CALENDAR_DAYS),
                        )
                    )
                    .order_by(
                        _MEMBERSHIP_REVISION.c.coverage_end.desc(),
                        _MEMBERSHIP_REVISION.c.knowledge_cutoff_at.desc(),
                    )
                    .limit(1)
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                return None
            count = connection.scalar(
                select(func.count())
                .select_from(_MEMBERSHIP)
                .where(_MEMBERSHIP.c.membership_revision_id == row["membership_revision_id"])
            )
        return CurrentMembershipPublication(
            universe_definition_id=row["universe_definition_id"],
            membership_revision_id=row["membership_revision_id"],
            content_fingerprint=str(row["content_fingerprint"]),
            membership_count=int(count or 0),
            coverage_end=row["coverage_end"],
            knowledge_cutoff_at=row["knowledge_cutoff_at"],
            reused=True,
            listing_observed_session=date.fromisoformat(
                row.get("disclosure_document", {}).get("listing_observed_session")
                or str(row["coverage_end"])
            ),
        )

    def publish(
        self,
        evidence: CurrentSp500Evidence,
        *,
        state_street_snapshot_id: uuid.UUID,
        nasdaq_listed_snapshot_id: uuid.UUID,
        other_listed_snapshot_id: uuid.UUID,
    ) -> CurrentMembershipPublication:
        methodology_document = _current_methodology_document()
        methodology_fingerprint = sha256_hexdigest(methodology_document)
        universe_definition_id = _current_universe_definition_id(self.universe_key)
        with self._engine.begin() as connection:
            sources = self._validate_sources(
                connection,
                state_street_snapshot_id=state_street_snapshot_id,
                nasdaq_listed_snapshot_id=nasdaq_listed_snapshot_id,
                other_listed_snapshot_id=other_listed_snapshot_id,
                evidence=evidence,
            )
            resolved = self._resolve_catalog(connection, evidence)
            members = tuple(
                {
                    "security_sid": security_sid,
                    "listing_sid": listing_sid,
                    "effective_from": evidence.as_of_session,
                    "effective_to": None,
                    "source_fingerprint": constituent.source_fingerprint,
                }
                for constituent, security_sid, listing_sid in resolved
            )
            content_fingerprint = sha256_hexdigest(
                {
                    "universe_definition_id": universe_definition_id,
                    "as_of_session": evidence.as_of_session,
                    "knowledge_cutoff_at": evidence.knowledge_cutoff_at,
                    "source_snapshots": sources,
                    "members": members,
                    "excluded_non_security_rows": evidence.excluded_non_security_rows,
                    "parser_policy": CURRENT_MEMBERSHIP_PARSER_POLICY,
                }
            )
            membership_revision_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"MigratoryBird-v0.24:membership-revision:{content_fingerprint}",
            )
            existing = connection.scalar(
                select(_MEMBERSHIP_REVISION.c.membership_revision_id).where(
                    _MEMBERSHIP_REVISION.c.membership_revision_id == membership_revision_id
                )
            )
            if existing is not None:
                return CurrentMembershipPublication(
                    universe_definition_id=universe_definition_id,
                    membership_revision_id=membership_revision_id,
                    content_fingerprint=content_fingerprint,
                    membership_count=len(members),
                    coverage_end=evidence.as_of_session,
                    knowledge_cutoff_at=evidence.knowledge_cutoff_at,
                    reused=True,
                    listing_observed_session=evidence.listing_observed_session,
                )
            if (
                connection.scalar(
                    select(_UNIVERSE.c.universe_definition_id).where(
                        _UNIVERSE.c.universe_definition_id == universe_definition_id
                    )
                )
                is None
            ):
                connection.execute(
                    insert(_UNIVERSE).values(
                        universe_definition_id=universe_definition_id,
                        universe_key=self.universe_key,
                        membership_mode="current_snapshot",
                        methodology_document=methodology_document,
                        methodology_fingerprint=methodology_fingerprint,
                    )
                )
            artifact_id = uuid.uuid5(
                uuid.NAMESPACE_URL,
                f"MigratoryBird-v0.24:artifact:membership-revision:{content_fingerprint}",
            )
            connection.execute(
                insert(_ARTIFACT).values(
                    artifact_id=artifact_id,
                    artifact_type="membership_revision",
                    artifact_key=f"{self.universe_key}:{content_fingerprint}",
                    semantic_fingerprint=content_fingerprint,
                    content_hash=content_fingerprint,
                    storage_uri=None,
                    metadata_document={
                        "membership_mode": "current_snapshot",
                        "parser_policy": CURRENT_MEMBERSHIP_PARSER_POLICY,
                        "source_snapshot_ids": [str(snapshot) for snapshot, _, _ in sources],
                    },
                    published_at=evidence.knowledge_cutoff_at,
                )
            )
            for ordinal, (_, artifact, role) in enumerate(sources):
                dependency_id = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"MigratoryBird-v0.24:dependency:{artifact_id}:{artifact}:{role}",
                )
                connection.execute(
                    insert(_DEPENDENCY).values(
                        artifact_dependency_id=dependency_id,
                        artifact_id=artifact_id,
                        depends_on_artifact_id=artifact,
                        role=role,
                        ordinal=ordinal,
                    )
                )
            exchange_counts: dict[str, int] = {}
            for constituent in evidence.constituents:
                exchange_counts[constituent.venue_mic] = (
                    exchange_counts.get(constituent.venue_mic, 0) + 1
                )
            connection.execute(
                insert(_MEMBERSHIP_REVISION).values(
                    membership_revision_id=membership_revision_id,
                    universe_definition_id=universe_definition_id,
                    artifact_id=artifact_id,
                    knowledge_cutoff_at=evidence.knowledge_cutoff_at,
                    coverage_start=evidence.as_of_session,
                    coverage_end=evidence.as_of_session,
                    content_fingerprint=content_fingerprint,
                    disclosure_document={
                        "membership_mode": "current_snapshot",
                        "parser_policy": CURRENT_MEMBERSHIP_PARSER_POLICY,
                        "current_member_count": len(members),
                        "venue_counts": dict(sorted(exchange_counts.items())),
                        "excluded_non_security_rows": list(evidence.excluded_non_security_rows),
                        "historical_pit_claimed": False,
                        "source_is_official_index_constituent_file": False,
                        "source_proxy": "State Street SPY daily holdings",
                        "listing_observed_session": str(
                            evidence.listing_observed_session or evidence.as_of_session
                        ),
                    },
                )
            )
            connection.execute(
                insert(_MEMBERSHIP),
                [
                    {
                        "membership_revision_id": membership_revision_id,
                        "universe_definition_id": universe_definition_id,
                        "security_sid": member["security_sid"],
                        "effective_from": member["effective_from"],
                        "effective_to": member["effective_to"],
                        "known_at": evidence.knowledge_cutoff_at,
                        "knowledge_class": ("current_public_proxy_nasdaq_trader_listing_confirmed"),
                        "source_fingerprint": member["source_fingerprint"],
                    }
                    for member in members
                ],
            )
        return CurrentMembershipPublication(
            universe_definition_id=universe_definition_id,
            membership_revision_id=membership_revision_id,
            content_fingerprint=content_fingerprint,
            membership_count=len(members),
            coverage_end=evidence.as_of_session,
            knowledge_cutoff_at=evidence.knowledge_cutoff_at,
            reused=False,
            listing_observed_session=evidence.listing_observed_session,
        )

    @staticmethod
    def _validate_sources(
        connection: Connection,
        *,
        state_street_snapshot_id: uuid.UUID,
        nasdaq_listed_snapshot_id: uuid.UUID,
        other_listed_snapshot_id: uuid.UUID,
        evidence: CurrentSp500Evidence,
    ) -> tuple[tuple[uuid.UUID, uuid.UUID, str], ...]:
        expected = (
            (
                state_street_snapshot_id,
                evidence.state_street_payload_hash,
                "current_membership_source",
            ),
            (
                nasdaq_listed_snapshot_id,
                evidence.nasdaq_listed_payload_hash,
                "current_nasdaq_listing_source",
            ),
            (
                other_listed_snapshot_id,
                evidence.other_listed_payload_hash,
                "current_other_exchange_listing_source",
            ),
        )
        resolved: list[tuple[uuid.UUID, uuid.UUID, str]] = []
        for snapshot_id, payload_hash, role in expected:
            row = (
                connection.execute(
                    select(_SOURCE.c.artifact_id, _SOURCE.c.content_hash).where(
                        _SOURCE.c.snapshot_id == snapshot_id
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None or row["content_hash"] != payload_hash:
                raise ValueError("current membership Source Snapshot does not resolve exactly")
            resolved.append((snapshot_id, row["artifact_id"], role))
        for payload_hash in sorted(
            {
                row["reviewed_source_payload_sha256"]
                for row in evidence.excluded_non_security_rows
                if "reviewed_source_payload_sha256" in row
            }
        ):
            row = (
                connection.execute(
                    select(_SOURCE.c.snapshot_id, _SOURCE.c.artifact_id)
                    .where(
                        _SOURCE.c.content_hash == payload_hash,
                        _SOURCE.c.fetched_at <= evidence.knowledge_cutoff_at,
                    )
                    .order_by(_SOURCE.c.fetched_at, _SOURCE.c.snapshot_id)
                    .limit(1)
                )
                .mappings()
                .one_or_none()
            )
            if row is None:
                raise ValueError("current_proxy_classification_source_missing")
            from style_rotation.data.ingestion.lake import DockerVolumeBlobStore

            DockerVolumeBlobStore().read(payload_hash)
            resolved.append(
                (row["snapshot_id"], row["artifact_id"], "current_proxy_classification_source")
            )
        return tuple(resolved)

    @staticmethod
    def _resolve_catalog(
        connection: Connection,
        evidence: CurrentSp500Evidence,
    ) -> tuple[tuple[CurrentSp500Constituent, uuid.UUID, uuid.UUID], ...]:
        identifier_rows = tuple(connection.execute(select(_IDENTIFIER)).mappings())
        cusip_map: dict[str, set[uuid.UUID]] = {}
        symbol_map: dict[str, set[uuid.UUID]] = {}
        for row in identifier_rows:
            if row["provider_key"] == "state_street_spy" and row["identifier_type"] == "cusip":
                cusip_map.setdefault(str(row["identifier_value"]), set()).add(row["security_sid"])
            if row["provider_key"] == "yahoo_yfinance" and row["identifier_type"] in {
                "acquisition_symbol_hint",
                "acquisition_symbol_current",
                "provider_symbol",
            }:
                symbol_map.setdefault(_provider_symbol(str(row["identifier_value"])), set()).add(
                    row["security_sid"]
                )
        listing_map: dict[uuid.UUID, list[dict[str, Any]]] = {}
        for row in connection.execute(select(_LISTING)).mappings():
            listing_map.setdefault(row["security_sid"], []).append(dict(row))
        resolved: list[tuple[CurrentSp500Constituent, uuid.UUID, uuid.UUID]] = []
        observed_listing_day = evidence.listing_observed_session or evidence.as_of_session
        through = observed_listing_day + timedelta(days=1)
        for item in evidence.constituents:
            by_cusip = cusip_map.get(item.cusip, set())
            by_symbol = symbol_map.get(item.yahoo_symbol, set())
            if len(by_cusip) > 1 or len(by_symbol) > 1:
                raise ValueError(f"ambiguous current Security identity: {item.yahoo_symbol}")
            if by_cusip and by_symbol and by_cusip != by_symbol:
                raise ValueError(f"CUSIP/symbol Security identity conflict: {item.yahoo_symbol}")
            candidates = by_cusip or by_symbol
            if candidates:
                security_sid = next(iter(candidates))
            else:
                security_sid = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"MigratoryBird-v0.24:security:cusip:{item.cusip}",
                )
                connection.execute(
                    insert(_SECURITY).values(
                        security_sid=security_sid,
                        security_key=f"v024:cusip:{item.cusip.lower()}",
                        name=item.name,
                        instrument_family="stock",
                        status="active",
                    )
                )
                listing_map[security_sid] = []
            exact_listings = [
                row
                for row in listing_map.get(security_sid, [])
                if row["venue_mic"] == item.venue_mic
                and row["currency"] == item.currency
                and row["calendar_key"] == "XNYS"
                and (row["valid_to"] is None or observed_listing_day < row["valid_to"])
            ]
            if len(exact_listings) > 1:
                raise ValueError(f"multiple authoritative current Listings: {item.yahoo_symbol}")
            if exact_listings:
                listing_sid = exact_listings[0]["listing_sid"]
                require_reviewed_listing_change(
                    connection,
                    security_sid,
                    listing_sid,
                    listing_map.get(security_sid, []),
                    candidate_venue=item.venue_mic,
                    candidate_currency=item.currency,
                    known_at=evidence.knowledge_cutoff_at,
                )
            else:
                valid_from = observed_listing_day
                listing_sid = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"MigratoryBird-v0.24:listing:{security_sid}:{item.venue_mic}:"
                    f"{item.currency}:XNYS",
                )
                require_reviewed_listing_change(
                    connection,
                    security_sid,
                    listing_sid,
                    listing_map.get(security_sid, []),
                    candidate_venue=item.venue_mic,
                    candidate_currency=item.currency,
                    known_at=evidence.knowledge_cutoff_at,
                )
                connection.execute(
                    insert(_LISTING).values(
                        listing_sid=listing_sid,
                        security_sid=security_sid,
                        market_key="US",
                        venue_mic=item.venue_mic,
                        currency=item.currency,
                        calendar_key="XNYS",
                        valid_from=valid_from,
                        valid_to=None,
                    )
                )
                listing_map.setdefault(security_sid, []).append(
                    {
                        "listing_sid": listing_sid,
                        "security_sid": security_sid,
                        "venue_mic": item.venue_mic,
                        "currency": item.currency,
                        "calendar_key": "XNYS",
                        "valid_from": valid_from,
                        "valid_to": None,
                    }
                )
            identifiers = (
                ("state_street_spy", "cusip", item.cusip),
                (
                    "nasdaq_trader",
                    "listed_symbol_exchange",
                    f"{item.listing_source}:{item.yahoo_symbol}:"
                    f"{item.exchange_code}:{item.venue_mic}",
                ),
                ("yahoo_yfinance", "acquisition_symbol_current", item.yahoo_symbol),
            )
            for provider_key, identifier_type, value in identifiers:
                overlaps = [
                    row
                    for row in identifier_rows
                    if row["provider_key"] == provider_key
                    and row["identifier_type"] == identifier_type
                    and row["identifier_value"] == value
                    and (row["valid_from"] is None or row["valid_from"] < through)
                    and (row["valid_to"] is None or row["valid_to"] > observed_listing_day)
                ]
                if overlaps:
                    if any(
                        row["security_sid"] != security_sid
                        or row["listing_sid"] not in (None, listing_sid)
                        for row in overlaps
                    ):
                        raise ValueError("current_identifier_overlap_conflict:" + value)
                    # Re-observation changes source evidence, not the identity
                    # interval. Keep the original interval and its evidence;
                    # the new membership artifact retains the new source receipt.
                    continue
                semantic = {
                    "security_sid": security_sid,
                    "listing_sid": listing_sid,
                    "provider_key": provider_key,
                    "identifier_type": identifier_type,
                    "identifier_value": value,
                    "valid_from": observed_listing_day,
                    "valid_to": through,
                    "membership_evidence_fingerprint": evidence.fingerprint,
                }
                fingerprint = sha256_hexdigest(semantic)
                identifier_id = uuid.uuid5(
                    uuid.NAMESPACE_URL,
                    f"MigratoryBird-v0.24:identifier:{fingerprint}",
                )
                if (
                    connection.scalar(
                        select(_IDENTIFIER.c.identifier_interval_id).where(
                            _IDENTIFIER.c.identifier_interval_id == identifier_id
                        )
                    )
                    is None
                ):
                    connection.execute(
                        insert(_IDENTIFIER).values(
                            identifier_interval_id=identifier_id,
                            security_sid=security_sid,
                            listing_sid=listing_sid,
                            provider_key=provider_key,
                            identifier_type=identifier_type,
                            identifier_value=value,
                            valid_from=observed_listing_day,
                            valid_to=through,
                            evidence_fingerprint=fingerprint,
                        )
                    )
            resolved.append((item, security_sid, listing_sid))
        return tuple(resolved)


def _current_methodology_document() -> dict[str, Any]:
    return {
        "membership_source": "state_street_spy_daily_holdings",
        "listing_source": "nasdaq_trader_current_symbol_directories",
        "membership_semantics": "current_public_proxy_not_official_historical_pit",
        "security_resolution": "cusip_then_unique_reviewed_yahoo_symbol",
        "venue_mapping": {
            "nasdaqlisted": "XNAS",
            "otherlisted": _OTHER_EXCHANGE_TO_MIC,
        },
        "non_security_rows": "cash_and_explicit_contra_rows_excluded_and_disclosed",
    }


def _current_universe_definition_id(universe_key: str) -> uuid.UUID:
    methodology_fingerprint = sha256_hexdigest(_current_methodology_document())
    return uuid.uuid5(
        uuid.NAMESPACE_URL,
        f"MigratoryBird-v0.24:universe:{universe_key}:{methodology_fingerprint}",
    )


def _parse_state_street_rows(payload: bytes) -> tuple[date, tuple[dict[str, str], ...]]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(payload))
        shared_root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
        shared = [
            "".join(node.text or "" for node in item.findall(".//m:t", _XLSX_NS))
            for item in shared_root.findall("m:si", _XLSX_NS)
        ]
        sheet = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    except (KeyError, ET.ParseError, zipfile.BadZipFile) as error:
        raise ValueError("State Street holdings payload is not the expected XLSX") from error
    rows: list[dict[str, str]] = []
    for row_node in sheet.findall(".//m:row", _XLSX_NS):
        values: dict[str, str] = {}
        for cell in row_node.findall("m:c", _XLSX_NS):
            reference = str(cell.get("r", ""))
            column = "".join(character for character in reference if character.isalpha())
            value_node = cell.find("m:v", _XLSX_NS)
            value = "" if value_node is None or value_node.text is None else value_node.text
            if cell.get("t") == "s" and value:
                value = shared[int(value)]
            values[column] = value
        rows.append(values)
    holdings_text = next((row.get("B", "") for row in rows if row.get("A") == "Holdings:"), "")
    try:
        as_of = datetime.strptime(holdings_text, "As of %d-%b-%Y").date()
    except ValueError as error:
        raise ValueError("State Street holdings as-of date is missing or invalid") from error
    header_ordinal = next(
        (
            ordinal
            for ordinal, row in enumerate(rows)
            if row.get("A") == "Name" and row.get("B") == "Ticker"
        ),
        None,
    )
    if header_ordinal is None:
        raise ValueError("State Street holdings header is missing")
    headers = rows[header_ordinal]
    by_column = {column: name for column, name in headers.items() if name}
    holdings: list[dict[str, str]] = []
    for values in rows[header_ordinal + 1 :]:
        if not values:
            break
        mapped = {name: values.get(column, "") for column, name in by_column.items()}
        if any(mapped.values()):
            holdings.append(mapped)
    return as_of, tuple(holdings)


def listing_directory_session(*payloads):
    """Directory timestamp is an observation date, never a historical effective date."""
    dates = set()
    for payload in payloads:
        match = re.search(rb"File Creation Time: (\d{8})", payload)
        if match:
            dates.add(datetime.strptime(match[1].decode(), "%m%d%Y").date())
    if len(dates) > 1:
        raise ValueError("listing_directory_observation_dates_differ")
    return next(iter(dates), None)


def require_reviewed_listing_change(
    connection,
    security_sid,
    listing_sid,
    existing,
    *,
    candidate_venue=None,
    candidate_currency="USD",
    known_at=None,
):
    """Do not publish a new conflicting primary listing then break all readers."""
    if any(
        r.get("market_key", "US") != "US"
        or r.get("currency", candidate_currency) != candidate_currency
        or r.get("calendar_key", "XNYS") != "XNYS"
        for r in existing
        if r["venue_mic"] != "UNRESOLVED"
    ):
        raise ValueError("current_listing_change_market_currency_mismatch")
    others = [
        r
        for r in existing
        if r["listing_sid"] != listing_sid and r["venue_mic"] not in {"UNRESOLVED", candidate_venue}
    ]
    if not others:
        return
    reviewed = set(
        connection.execute(
            text(
                "SELECT from_listing_sid,to_listing_sid FROM catalog.listing_transition "
                "WHERE security_sid=:sid AND (:known IS NULL OR known_at<=:known)"
            ),
            dict(sid=security_sid, known=known_at),
        ).all()
    )
    connected = {listing_sid}
    while True:
        more = {node for edge in reviewed if set(edge) & connected for node in edge}
        if more <= connected:
            break
        connected |= more
    if any(r["listing_sid"] not in connected for r in others):
        raise ValueError("current_listing_change_requires_dated_review:" + str(security_sid))


def _parse_listing_directories(
    nasdaq_listed_payload: bytes,
    other_listed_payload: bytes,
) -> dict[str, tuple[dict[str, str], ...]]:
    nasdaq_rows = _parse_pipe_directory(
        nasdaq_listed_payload,
        expected_headers=(
            "Symbol",
            "Security Name",
            "Market Category",
            "Test Issue",
            "Financial Status",
            "Round Lot Size",
            "ETF",
            "NextShares",
        ),
        source="nasdaqlisted",
    )
    other_rows = _parse_pipe_directory(
        other_listed_payload,
        expected_headers=(
            "ACT Symbol",
            "Security Name",
            "Exchange",
            "CQS Symbol",
            "ETF",
            "Round Lot Size",
            "Test Issue",
            "NASDAQ Symbol",
        ),
        source="otherlisted",
    )
    by_symbol: dict[str, list[dict[str, str]]] = {}
    for row in nasdaq_rows:
        if row["Test Issue"] != "N":
            continue
        symbol = _provider_symbol(row["Symbol"])
        by_symbol.setdefault(symbol, []).append(
            {
                "listing_source": "nasdaqlisted",
                "exchange_code": row["Market Category"],
                "venue_mic": "XNAS",
                "is_etf": row["ETF"],
            }
        )
    for row in other_rows:
        if row["Test Issue"] != "N":
            continue
        symbol = _provider_symbol(row["ACT Symbol"])
        exchange_code = row["Exchange"]
        by_symbol.setdefault(symbol, []).append(
            {
                "listing_source": "otherlisted",
                "exchange_code": exchange_code,
                "venue_mic": _OTHER_EXCHANGE_TO_MIC.get(
                    exchange_code, f"UNSUPPORTED:{exchange_code}"
                ),
                "is_etf": row["ETF"],
            }
        )
    return {key: tuple(value) for key, value in by_symbol.items()}


def _parse_pipe_directory(
    payload: bytes,
    *,
    expected_headers: tuple[str, ...],
    source: str,
) -> tuple[dict[str, str], ...]:
    try:
        lines = [line.strip() for line in payload.decode("utf-8-sig").splitlines()]
    except UnicodeDecodeError as error:
        raise ValueError(f"Nasdaq Trader {source} payload is not UTF-8 text") from error
    nonempty = [line for line in lines if line]
    if len(nonempty) < 2 or not nonempty[-1].startswith("File Creation Time: "):
        raise ValueError(f"Nasdaq Trader {source} payload has no completeness footer")
    headers = tuple(nonempty[0].split("|"))
    if headers != expected_headers:
        raise ValueError(f"Nasdaq Trader {source} schema changed")
    rows: list[dict[str, str]] = []
    for line in nonempty[1:-1]:
        values = tuple(line.split("|"))
        if len(values) != len(headers):
            raise ValueError(f"Nasdaq Trader {source} row shape changed")
        rows.append(dict(zip(headers, values, strict=True)))
    if not rows:
        raise ValueError(f"Nasdaq Trader {source} payload contains no securities")
    return tuple(rows)


def _provider_symbol(value: str) -> str:
    return value.strip().upper().replace(".", "-")


def _json_document(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))
