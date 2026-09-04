from __future__ import annotations

import uuid
from datetime import date

from style_rotation.catalog.asset_repository import (
    ResearchAssetCollection,
    ResearchAssetMember,
)

_EXACT20 = (
    (
        "4c9d81c0-0807-4783-8969-d25281b102b2",
        "spy",
        "State Street SPDR S&P 500 ETF Trust",
        "broad_market",
        "SPY",
        "1993-01-22",
        "ARCX",
    ),
    (
        "6ec7ff5b-14c9-452e-a66a-48b9f7386d50",
        "rsp",
        "Invesco S&P 500 Equal Weight ETF",
        "broad_market",
        "RSP",
        "2003-04-24",
        "ARCX",
    ),
    (
        "bba8806c-ef56-47b8-821c-9ef3c004e9bb",
        "qqq",
        "Invesco QQQ Trust",
        "broad_market",
        "QQQ",
        "1999-03-10",
        "XNAS",
    ),
    (
        "edb989a0-2d0a-4df8-9eea-b9e7936ae6eb",
        "vti",
        "Vanguard Total Stock Market ETF",
        "broad_market",
        "VTI",
        "2001-05-24",
        "ARCX",
    ),
    (
        "3cbb2da2-da37-458c-9027-53835b6ca41e",
        "iwm",
        "iShares Russell 2000 ETF",
        "broad_market",
        "IWM",
        "2000-05-22",
        "ARCX",
    ),
    (
        "ac283cef-8eee-450f-ac6c-1939395caefa",
        "iwf",
        "iShares Russell 1000 Growth ETF",
        "style",
        "IWF",
        "2000-05-22",
        "ARCX",
    ),
    (
        "9a1db099-59b9-4514-8fee-fd21890ffd21",
        "iwd",
        "iShares Russell 1000 Value ETF",
        "style",
        "IWD",
        "2000-05-22",
        "ARCX",
    ),
    (
        "6cc1bf09-2ecc-4ae1-a100-558f803d4b9f",
        "iwo",
        "iShares Russell 2000 Growth ETF",
        "style",
        "IWO",
        "2000-07-24",
        "ARCX",
    ),
    (
        "45dc5bd7-8359-44e2-b83d-c379ac057fc4",
        "iwn",
        "iShares Russell 2000 Value ETF",
        "style",
        "IWN",
        "2000-07-24",
        "ARCX",
    ),
    (
        "ae53671c-7f9e-4ff3-bdc8-67b9cd889fda",
        "xlk",
        "Technology Select Sector SPDR Fund",
        "sector",
        "XLK",
        "1998-12-16",
        "ARCX",
    ),
    (
        "9f3cf69b-c626-47fe-b1bf-e6874d9470f6",
        "xlf",
        "Financial Select Sector SPDR Fund",
        "sector",
        "XLF",
        "1998-12-16",
        "ARCX",
    ),
    (
        "8625b51b-25c3-4695-863b-32e947a49e1b",
        "xlv",
        "Health Care Select Sector SPDR Fund",
        "sector",
        "XLV",
        "1998-12-16",
        "ARCX",
    ),
    (
        "e2ca1d62-b53b-4a7f-8f6f-d9d54224a93c",
        "xly",
        "Consumer Discretionary Select Sector SPDR Fund",
        "sector",
        "XLY",
        "1998-12-16",
        "ARCX",
    ),
    (
        "2ae36ff4-0073-4d0b-accd-918e385759d9",
        "xlp",
        "Consumer Staples Select Sector SPDR Fund",
        "sector",
        "XLP",
        "1998-12-16",
        "ARCX",
    ),
    (
        "bf2a24eb-cf5e-4df5-bb9a-9baf4626db1d",
        "xli",
        "Industrial Select Sector SPDR Fund",
        "sector",
        "XLI",
        "1998-12-16",
        "ARCX",
    ),
    (
        "388c6362-26e8-4d39-b9d0-8cbb52be315e",
        "xle",
        "Energy Select Sector SPDR Fund",
        "sector",
        "XLE",
        "1998-12-16",
        "ARCX",
    ),
    (
        "972ef1ad-7ccb-441b-8717-b01d5057e856",
        "xlu",
        "Utilities Select Sector SPDR Fund",
        "sector",
        "XLU",
        "1998-12-16",
        "ARCX",
    ),
    (
        "efc4c1bd-66b1-469e-88f8-845e746c4539",
        "shy",
        "iShares 1-3 Year Treasury Bond ETF",
        "treasury",
        "SHY",
        "2002-07-22",
        "XNAS",
    ),
    (
        "b22af321-533e-4b04-b249-8e68566c2c44",
        "ief",
        "iShares 7-10 Year Treasury Bond ETF",
        "treasury",
        "IEF",
        "2002-07-22",
        "XNAS",
    ),
    (
        "9bc53619-03e3-4f58-90c7-5ed33ba31652",
        "tlt",
        "iShares 20+ Year Treasury Bond ETF",
        "treasury",
        "TLT",
        "2002-07-22",
        "XNAS",
    ),
)


def exact20_collection() -> ResearchAssetCollection:
    """Return stable test data; this fixture is not an active asset contract."""

    members = []
    for ordinal, row in enumerate(_EXACT20):
        security_id, key, name, role, symbol, valid_from, venue = row
        security_sid = uuid.UUID(security_id)
        start = date.fromisoformat(valid_from)
        members.append(
            ResearchAssetMember(
                ordinal=ordinal,
                security_sid=security_sid,
                listing_sid=uuid.uuid5(
                    security_sid,
                    f"evidence-listing:{venue}",
                ),
                security_key=key,
                name=name,
                research_role=role,
                provider_symbol=symbol,
                provider_symbol_valid_from=start,
                listing_valid_from=start,
                venue_mic=venue,
                currency="USD",
            )
        )
    return ResearchAssetCollection(
        asset_contract_version="test-evidence",
        collection_key="us_etf_exact20_v1",
        name="Exact20 test evidence",
        members=tuple(members),
    )
