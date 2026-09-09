from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from style_rotation.api.app import create_app
from style_rotation.catalog.asset_information import (
    AssetInformation,
    AssetInformationCatalog,
    AssetInformationIdentity,
)
from style_rotation.data.asset_pool import (
    AssetPoolSelectableAsset,
    AssetPoolSelectableCatalog,
)

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "evidence/v0.24/asset_information.v0.24.0.json"


def _identity(
    symbol: str,
    *,
    market_key: str = "US",
    instrument_family: str = "etf",
    name: str = "Test Asset",
) -> AssetInformationIdentity:
    return AssetInformationIdentity(
        security_sid=uuid.uuid5(uuid.NAMESPACE_URL, f"asset-information:{symbol}"),
        security_key=symbol.lower(),
        symbol=symbol,
        name=name,
        market_key=market_key,
        instrument_family=instrument_family,
    )


def test_asset_information_is_explicitly_not_a_runtime_contract() -> None:
    document = json.loads(CATALOG.read_text(encoding="utf-8"))
    assert document["document_role"] == "research_information_not_runtime_contract"
    assert document["policy"]["runtime_effect"] == "none"
    assert document["policy"]["missing_information_effect"] == (
        "show_identity_only_never_block_research"
    )
    assert len(document["profiles"]) == 36
    assert document["stock_references"][0]["evidence_role"] == (
        "dated_company_description_only_not_membership_or_pit_authority"
    )
    assert len(
        {(item["market_key"], item["symbol"]) for item in document["profiles"]}
    ) == 36


def test_curated_etf_profile_and_identity_only_stock_are_both_publishable() -> None:
    catalog = AssetInformationCatalog.from_path(CATALOG)
    spy = catalog.seed(_identity("SPY", name="SPDR S&P 500 ETF Trust"))
    historical_stock = catalog.seed(
        _identity(
            "OLD",
            instrument_family="stock",
            name="Historical Company",
        )
    )

    assert spy.information_quality == "curated"
    assert spy.classification_document["classification_key"] == (
        "broad_market_cap_weighted"
    )
    assert "标普 500" in spy.summary_zh
    assert spy.source_document
    assert historical_stock.information_quality == "identity_only"
    assert "不应" in historical_stock.research_notes_zh
    assert historical_stock.classification_document == {
        "classification_key": "identity_only",
        "classification_role": "descriptive_only",
    }


def test_cn_etf_profile_is_curated_but_never_changes_runtime_identity() -> None:
    catalog = AssetInformationCatalog.from_path(CATALOG)
    profile = catalog.seed(
        _identity(
            "510300",
            market_key="CN",
            name="300ETF",
        )
    )

    assert profile.information_quality == "curated"
    assert profile.identity.market_key == "CN"
    assert profile.identity.instrument_family == "etf"
    assert profile.classification_document["classification_role"] == "descriptive_only"
    assert any(
        source["source_type"] == "reviewed_internal"
        for source in profile.source_document
    )


def test_current_sp500_reference_enriches_description_but_never_membership() -> None:
    catalog = AssetInformationCatalog.from_path(CATALOG)
    apple = catalog.seed(
        _identity(
            "AAPL",
            instrument_family="stock",
            name="Apple Inc.",
        )
    )

    assert apple.information_quality == "curated"
    assert apple.classification_document["gics_sector"] == "Information Technology"
    assert apple.classification_document["classification_role"] == "descriptive_only"
    assert "不是历史成分证据" in apple.research_notes_zh


def test_catalog_rejects_any_attempt_to_make_information_operational() -> None:
    document = json.loads(CATALOG.read_text(encoding="utf-8"))
    document["policy"]["runtime_effect"] = "asset_admission"

    try:
        AssetInformationCatalog(document)
    except ValueError as error:
        assert "no runtime effect" in str(error)
    else:  # pragma: no cover
        raise AssertionError("operational descriptive metadata was accepted")


class _Reader:
    def database_revision(self) -> str:
        return "20260909_015_asset_information"


class _AssetPools:
    def __init__(self, security_sid: uuid.UUID) -> None:
        self.security_sid = security_sid

    def list_selectable_assets(
        self,
        *,
        profile: str,
        activation_channel: str,
    ) -> AssetPoolSelectableCatalog:
        assert profile == "research_backtest"
        assert activation_channel == "research_us_etf_exact20"
        return AssetPoolSelectableCatalog(
            asset_pool_revision_id=uuid.UUID("11111111-1111-4111-8111-111111111111"),
            activation_channel=activation_channel,
            release_fingerprint="a" * 64,
            items=(
                AssetPoolSelectableAsset(
                    security_sid=self.security_sid,
                    security_key="spy",
                    symbol="SPY",
                    name="SPDR S&P 500 ETF Trust",
                    market_key="US",
                    instrument_family="etf",
                    venue_mic="ARCX",
                    currency="USD",
                    calendar_key="XNYS",
                    available_from=date(1993, 1, 29),
                    available_to=None,
                    interval_count=1,
                    currently_available=True,
                ),
            ),
        )


class _Information:
    def __init__(self, record: AssetInformation) -> None:
        self.record = record

    def get(self, security_sid: uuid.UUID) -> AssetInformation:
        assert security_sid == self.record.security_sid
        return self.record


def test_asset_information_api_is_pool_scoped_and_read_only() -> None:
    security_sid = uuid.UUID("22222222-2222-4222-8222-222222222222")
    record = AssetInformation(
        security_sid=security_sid,
        information_version="0.24.0",
        information_quality="curated",
        summary_zh="SPY 跟踪标普 500。",
        summary_en="SPY tracks the S&P 500.",
        research_notes_zh="研究基准。",
        research_notes_en="Research benchmark.",
        classification_document={
            "classification_key": "broad_market_cap_weighted",
            "classification_role": "descriptive_only",
        },
        source_document=(
            {
                "source_type": "issuer",
                "label": "State Street",
                "uri": "https://example.test/spy",
                "as_of": None,
            },
        ),
        information_fingerprint="b" * 64,
        updated_at=datetime(2026, 9, 9, tzinfo=UTC),
    )
    app = create_app(
        _Reader(),
        asset_pools=_AssetPools(security_sid),  # type: ignore[arg-type]
        asset_information=_Information(record),
    )
    with TestClient(app) as client:
        response = client.get(
            f"/api/v2/current/asset-pools/research_us_etf_exact20/assets/"
            f"{security_sid}/information"
        )
        outside = client.get(
            "/api/v2/current/asset-pools/research_us_etf_exact20/assets/"
            "33333333-3333-4333-8333-333333333333/information"
        )

    assert response.status_code == 200
    assert response.json()["information_quality"] == "curated"
    assert response.json()["classification"]["classification_role"] == (
        "descriptive_only"
    )
    assert response.json()["market_key"] == "US"
    assert outside.status_code == 404
    assert outside.json()["code"] == "asset_information_not_in_pool"
