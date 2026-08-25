from __future__ import annotations

import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

from style_rotation.catalog.asset_registry import publish_asset_registry
from style_rotation.catalog.scope import publish_research_scope
from style_rotation.data.calendar import CalendarPublicationService, XNYSCalendarGenerator
from style_rotation.data.publication import CanonicalDataPublicationService
from style_rotation.data.service import SnapshotInput, SourceSnapshotService, publish_data_contracts
from style_rotation.persistence.database import reset_database
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.v023.context_reference_assets import publish_context_reference_assets

pytestmark = pytest.mark.integration
DATABASE_URL = os.getenv("STYLE_ROTATION_TEST_DATABASE_URL")


def _snapshot(
    service: SourceSnapshotService,
    subject: str,
    payload: bytes,
    fetched_at: datetime,
) -> object:
    market = subject != "DGS3MO"
    return service.publish(
        SnapshotInput(
            series_key="us_etf_daily_market" if market else "dgs3mo_daily",
            series_version=1,
            snapshot_key=f"{subject.lower()}-{fetched_at:%Y%m%dT%H%M%S%fZ}",
            requested_at=fetched_at - timedelta(seconds=1),
            fetched_at=fetched_at,
            as_of_at=fetched_at,
            media_type="text/csv",
            request_parameters={"tickers": subject} if market else {"id": subject},
            response_metadata={"fixture": True},
            raw_payload=payload,
        )
    )


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_canonical_market_and_rate_are_typed_reusable_and_frozen() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)
    publish_research_scope(engine, Path("v0.2/catalogs/research_scope.v0.2.0.json"))
    publish_data_contracts(engine, Path("v0.2/catalogs/data_contracts.v0.2.0.json"))
    calendar = CalendarPublicationService(engine).publish(
        XNYSCalendarGenerator().generate(date(2026, 7, 30), date(2026, 7, 30))
    )
    snapshots = SourceSnapshotService(engine)
    fetched = datetime(2026, 8, 3, 1, 0, tzinfo=UTC)
    header = "session_date,Open,High,Low,Close,Adj Close,Volume,Dividends,Stock Splits\n"
    market_ids = []
    for ordinal, symbol in enumerate(("IWF", "IWD", "IWO", "IWN", "SPY")):
        row = f"2026-07-30,100,102,99,101,50.5,1000,{1.25 if symbol == 'IWF' else 0},0\n"
        published = _snapshot(
            snapshots, symbol, (header + row).encode(), fetched + timedelta(microseconds=ordinal)
        )
        market_ids.append(published.artifact_id)
    rate = _snapshot(
        snapshots,
        "DGS3MO",
        b"observation_date,DGS3MO\n2026-07-30,4.25\n",
        fetched + timedelta(microseconds=10),
    )
    service = CanonicalDataPublicationService(engine)

    market = service.publish_market(tuple(market_ids), calendar.artifact_id, version_number=1)
    market_reuse = service.publish_market(tuple(market_ids), calendar.artifact_id, version_number=1)
    rates = service.publish_rate(rate.artifact_id, version_number=1)
    rate_reuse = service.publish_rate(rate.artifact_id, version_number=1)
    assert market_reuse.reused is True
    assert market_reuse.artifact_id == market.artifact_id
    assert rate_reuse.reused is True
    assert rate_reuse.artifact_id == rates.artifact_id

    with engine.connect() as connection:
        counts = connection.execute(
            text(
                "SELECT (SELECT count(*) FROM data.daily_bar), "
                "(SELECT count(*) FROM data.corporate_action), "
                "(SELECT count(*) FROM data.rate_observation), "
                "(SELECT count(*) FROM data.dataset_coverage)"
            )
        ).one()
        adjusted = connection.execute(
            text(
                "SELECT open_adj FROM data.daily_bar bar JOIN catalog.asset asset "
                "ON asset.asset_id = bar.asset_id WHERE asset.asset_key = 'iwf'"
            )
        ).scalar_one()
        available = connection.execute(
            text("SELECT available_date FROM data.rate_observation")
        ).scalar_one()
    assert counts == (5, 1, 1, 6)
    assert adjusted == Decimal("50.0000000000")
    assert available == date(2026, 7, 31)
    with (
        pytest.raises(Exception, match="only change while their artifact is draft"),
        engine.begin() as connection,
    ):
        connection.execute(text("UPDATE data.daily_bar SET close_adj = 1"))


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_additive_context_rate_contracts_publish_independent_series() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)
    publish_research_scope(engine, Path("v0.2/catalogs/research_scope.v0.2.0.json"))
    publish_data_contracts(engine, Path("v0.2/catalogs/data_contracts.v0.2.0.json"))
    publish_data_contracts(
        engine, Path("v0.23/catalogs/context_rate_data_contracts.v0.23.0.json")
    )
    snapshots = SourceSnapshotService(engine)
    fetched = datetime(2026, 8, 25, 1, 0, tzinfo=UTC)
    artifact_ids = {}
    for ordinal, series_id in enumerate(("DGS10", "DGS2")):
        published = snapshots.publish(
            SnapshotInput(
                series_key=f"{series_id.lower()}_daily",
                series_version=1,
                snapshot_key=f"{series_id.lower()}-20260825",
                requested_at=fetched - timedelta(seconds=1),
                fetched_at=fetched + timedelta(microseconds=ordinal),
                as_of_at=fetched + timedelta(microseconds=ordinal),
                media_type="text/csv",
                request_parameters={"id": series_id},
                response_metadata={"fixture": True},
                raw_payload=(
                    f"observation_date,{series_id}\n2026-08-24,{4.25 + ordinal}\n"
                ).encode(),
            )
        )
        artifact_ids[series_id] = published.artifact_id

    canonical = CanonicalDataPublicationService(engine)
    dgs10 = canonical.publish_rate(artifact_ids["DGS10"], version_number=1)
    dgs2 = canonical.publish_rate(artifact_ids["DGS2"], version_number=1)

    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT publication.dataset_key, observation.series_key "
                "FROM data.rate_observation observation "
                "JOIN data.dataset_publication publication ON "
                "publication.dataset_publication_id = observation.dataset_publication_id "
                "ORDER BY publication.dataset_key"
            )
        ).all()
    assert dgs10.artifact_id != dgs2.artifact_id
    assert rows == [("dgs10_canonical", "DGS10"), ("dgs2_canonical", "DGS2")]


@pytest.mark.skipif(not DATABASE_URL, reason="STYLE_ROTATION_TEST_DATABASE_URL is not set")
def test_vix_reference_market_is_non_tradable_canonical_input() -> None:
    assert DATABASE_URL is not None
    reset_database(DATABASE_URL, "style_rotation_test", "test")
    engine = create_postgres_engine(DATABASE_URL)
    publish_research_scope(engine, Path("v0.2/catalogs/research_scope.v0.2.0.json"))
    publish_asset_registry(engine, Path("v0.21/catalogs/assets.v0.21.1.json"))
    publish_context_reference_assets(engine)
    publish_data_contracts(engine, Path("v0.2/catalogs/data_contracts.v0.2.0.json"))
    publish_data_contracts(
        engine, Path("v0.23/catalogs/context_market_data_contracts.v0.23.1.json")
    )
    calendar = CalendarPublicationService(engine).publish(
        XNYSCalendarGenerator().generate(date(2026, 7, 30), date(2026, 7, 30))
    )
    fetched = datetime(2026, 8, 25, 1, 0, tzinfo=UTC)
    snapshot = SourceSnapshotService(engine).publish(
        SnapshotInput(
            series_key="us_market_reference_daily",
            series_version=1,
            snapshot_key="vix-20260825",
            requested_at=fetched - timedelta(seconds=1),
            fetched_at=fetched,
            as_of_at=fetched,
            media_type="text/csv",
            request_parameters={"ticker": "^VIX"},
            response_metadata={"fixture": True},
            raw_payload=(
                b"session_date,Open,High,Low,Close,Adj Close,Volume\n"
                b"2026-07-30,16,18,15,17,17,0\n"
            ),
        )
    )

    published = CanonicalDataPublicationService(engine).publish_reference_market(
        snapshot.artifact_id, calendar.artifact_id, version_number=1
    )

    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT publication.dataset_key, asset.asset_key, asset.asset_type, "
                "bar.close_raw FROM data.daily_bar bar "
                "JOIN data.dataset_publication publication ON "
                "publication.dataset_publication_id = bar.dataset_publication_id "
                "JOIN catalog.asset asset ON asset.asset_id = bar.asset_id"
            )
        ).one()
        reference_security = connection.execute(
            text(
                "SELECT profile.tradability FROM catalog.security_profile profile "
                "JOIN catalog.security security ON security.security_id = profile.security_id "
                "WHERE security.security_key = 'vix' ORDER BY profile.created_at DESC LIMIT 1"
            )
        ).scalar_one()
    assert published.reused is False
    assert row == ("vix_daily_canonical", "vix", "index", Decimal("17.0000000000"))
    assert reference_security == "reference_only"
