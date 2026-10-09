from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from xml.sax.saxutils import escape

import pytest

from style_rotation.data.current_membership import parse_current_sp500_evidence


def _payloads(*, as_of: date = date(2026, 9, 2), count: int = 500) -> tuple[bytes, bytes, bytes]:
    headings = [
        "Name",
        "Ticker",
        "Identifier",
        "SEDOL",
        "Weight",
        "Sector",
        "Shares Held",
        "Local Currency",
    ]
    rows = [
        ["Fund Name:", "State Street SPDR S&P 500 ETF Trust"],
        ["Ticker Symbol:", "SPY"],
        ["Holdings:", f"As of {as_of:%d-%b-%Y}"],
        [],
        headings,
    ]
    nasdaq_rows = [
        "Symbol|Security Name|Market Category|Test Issue|Financial Status|"
        "Round Lot Size|ETF|NextShares"
    ]
    other_rows = [
        "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|Test Issue|NASDAQ Symbol"
    ]
    for ordinal in range(count):
        symbol = f"T{ordinal:04d}"
        cusip = f"{ordinal:09d}"
        rows.append(
            [
                f"Issuer {ordinal}",
                symbol,
                cusip,
                "-",
                "0.2",
                "-",
                "1000",
                "USD",
            ]
        )
        if ordinal == 0:
            other_rows.append(f"{symbol}|Issuer {ordinal}|Z|{symbol}|N|100|N|{symbol}")
        else:
            nasdaq_rows.append(f"{symbol}|Issuer {ordinal}|Q|N|N|100|N|N")
    rows.extend(
        [
            ["US DOLLAR", "-", "999USDZ92", "-", "0.1", "-", "1", "USD"],
            ["CONTRA MERGER", "1234567D", "123456789", "-", "0", "-", "1", "USD"],
        ]
    )
    strings: list[str] = []
    index: dict[str, int] = {}

    def shared(value: object) -> int:
        text = str(value)
        if text not in index:
            index[text] = len(strings)
            strings.append(text)
        return index[text]

    sheet_rows: list[str] = []
    for row_number, values in enumerate(rows, start=1):
        cells = "".join(
            f'<c r="{chr(65 + column)}{row_number}" t="s"><v>{shared(value)}</v></c>'
            for column, value in enumerate(values)
        )
        sheet_rows.append(f'<row r="{row_number}">{cells}</row>')
    shared_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + "".join(f"<si><t>{escape(value)}</t></si>" for value in strings)
        + "</sst>"
    )
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(sheet_rows)}</sheetData></worksheet>"
    )
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr("xl/sharedStrings.xml", shared_xml)
        archive.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    nasdaq_rows.append("File Creation Time: 0903202607:00|||||||")
    other_rows.append("File Creation Time: 0903202607:00||||||")
    return (
        stream.getvalue(),
        "\n".join(nasdaq_rows).encode(),
        "\n".join(other_rows).encode(),
    )


def test_current_membership_cross_resolves_without_a_fixed_inventory_count() -> None:
    state_street, nasdaq_listed, other_listed = _payloads(count=500)
    evidence = parse_current_sp500_evidence(
        state_street,
        nasdaq_listed,
        other_listed,
        target_session=date(2026, 9, 2),
        knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
    )

    assert len(evidence.constituents) == 500
    assert evidence.constituents[0].venue_mic == "BATS"
    assert {item["kind"] for item in evidence.excluded_non_security_rows} == {
        "cash",
        "contra",
    }


def test_current_membership_accepts_latest_known_snapshot_before_target() -> None:
    state_street, nasdaq_listed, other_listed = _payloads(as_of=date(2026, 9, 1))
    evidence = parse_current_sp500_evidence(
        state_street,
        nasdaq_listed,
        other_listed,
        target_session=date(2026, 9, 2),
        knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
    )

    assert evidence.as_of_session == date(2026, 9, 1)


def test_current_membership_rejects_future_stale_or_unresolved_evidence() -> None:
    state_street, nasdaq_listed, other_listed = _payloads()
    with pytest.raises(ValueError, match="after the production target"):
        parse_current_sp500_evidence(
            state_street,
            nasdaq_listed,
            other_listed,
            target_session=date(2026, 9, 1),
            knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
        )

    with pytest.raises(ValueError, match="stale for the production target"):
        parse_current_sp500_evidence(
            state_street,
            nasdaq_listed,
            other_listed,
            target_session=date(2026, 9, 10),
            knowledge_cutoff_at=datetime(2026, 9, 10, tzinfo=UTC),
        )

    nasdaq_lines = nasdaq_listed.decode().splitlines()
    missing_last_security = "\n".join(nasdaq_lines[:-2] + nasdaq_lines[-1:]).encode()
    with pytest.raises(ValueError, match="unresolved securities"):
        parse_current_sp500_evidence(
            state_street,
            missing_last_security,
            other_listed,
            target_session=date(2026, 9, 2),
            knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
        )


def test_public_evidence_retries_transient_failure_without_changing_payload(monkeypatch):
    from email.message import Message
    from urllib.error import URLError

    from style_rotation.data import current_membership as module

    class Response(io.BytesIO):
        headers = Message()
        headers["Set-Cookie"] = "synthetic-session=not-a-real-credential"
        headers["ETag"] = "public-content-id"
        status = 200

        def geturl(self):
            return "https://example.test/listed.txt"

    attempts = []

    def request(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise URLError(TimeoutError())
        return Response(b"exact source bytes")

    monkeypatch.setattr(module, "urlopen", request)
    monkeypatch.setattr(module, "sleep", lambda _: None)
    result = module.fetch_public_evidence(
        provider_key="nasdaq_trader",
        url="https://example.test/listed.txt",
        series_key="test",
        user_agent="test-evidence-reader",
    )
    from style_rotation.data.ingestion.repository import _safe_metadata

    _safe_metadata(result.response_metadata)
    assert result.response_metadata["headers"] == {"etag": "public-content-id"}
    assert result.payload == b"exact source bytes"
    assert len(attempts) == 2


@pytest.mark.parametrize("status,attempt_count", [(404, 1), (503, 3)])
def test_public_evidence_stops_with_explicit_source_failure(monkeypatch, status, attempt_count):
    from urllib.error import HTTPError

    from style_rotation.data import current_membership as module

    attempts = []

    def request(*args, **kwargs):
        attempts.append(1)
        raise HTTPError("https://example.test", status, "unavailable", {}, None)

    monkeypatch.setattr(module, "urlopen", request)
    monkeypatch.setattr(module, "sleep", lambda _: None)
    with pytest.raises(module.PublicEvidenceUnavailableError, match="nasdaq_trader"):
        module.fetch_public_evidence(
            provider_key="nasdaq_trader",
            url="https://example.test/listed.txt",
            series_key="test",
            user_agent="test-evidence-reader",
        )
    assert len(attempts) == attempt_count


@pytest.mark.parametrize(
    "as_of,cusip,listed,accepted",
    [
        (date(2026, 9, 10), "30609A109", True, True),
        (date(2026, 9, 9), "30609A109", True, False),
        (date(2026, 9, 10), "30609A108", True, False),
        (date(2026, 9, 10), "30609A109", False, False),
    ],
)
def test_reviewed_placeholder_requires_identity_date_and_official_listing(
    monkeypatch, as_of, cusip, listed, accepted
):
    from style_rotation.data import current_membership as module

    payload, nasdaq, other = _payloads(as_of=as_of)
    _, rows = module._parse_state_street_rows(payload)
    replacement = dict(rows[0], Name="FALCON TOPCO INC", Ticker="2682320D", Identifier=cusip)
    monkeypatch.setattr(
        module, "_parse_state_street_rows", lambda _: (as_of, (replacement, *rows[1:]))
    )
    if listed:
        other = other.replace(
            b"File Creation Time:", b"OKE|ONEOK Inc.|N|OKE|N|100|N|OKE\nFile Creation Time:"
        )
    if not accepted:
        with pytest.raises(ValueError, match="unresolved securities"):
            module.parse_current_sp500_evidence(
                payload,
                nasdaq,
                other,
                target_session=as_of,
                knowledge_cutoff_at=datetime(2026, 9, 14, tzinfo=UTC),
            )
        return
    result = module.parse_current_sp500_evidence(
        payload,
        nasdaq,
        other,
        target_session=as_of,
        knowledge_cutoff_at=datetime(2026, 9, 14, tzinfo=UTC),
    )
    match = next(item for item in result.constituents if item.yahoo_symbol == "OKE")
    assert match.source_symbol == "2682320D"
    assert match.cusip == cusip
    assert match.venue_mic == "XNYS"
    assert len(result.constituents) == 500
    assert result.reviewed_symbol_mappings[0]["listed_symbol"] == "OKE"


@pytest.mark.parametrize("cusip,accepted", [("436CVR021", True), ("436CVR022", False)])
def test_renamed_hologic_cvr_is_excluded_only_by_reviewed_identity(monkeypatch, cusip, accepted):
    from style_rotation.data import current_membership as module

    payload, nasdaq, other = _payloads()
    as_of, rows = module._parse_state_street_rows(payload)
    cvr = dict(rows[0], Name="TPG INC", Ticker="2602335D", Identifier=cusip)
    monkeypatch.setattr(module, "_parse_state_street_rows", lambda _: (as_of, (*rows, cvr)))
    if not accepted:
        with pytest.raises(ValueError, match="unresolved securities"):
            module.parse_current_sp500_evidence(
                payload,
                nasdaq,
                other,
                target_session=as_of,
                knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
            )
        return
    result = module.parse_current_sp500_evidence(
        payload,
        nasdaq,
        other,
        target_session=as_of,
        knowledge_cutoff_at=datetime(2026, 9, 3, tzinfo=UTC),
    )
    assert len(result.constituents) == 500
    assert result.excluded_non_security_rows[-1]["kind"] == "non_tradable_cvr"
    assert result.excluded_non_security_rows[-1]["cusip"] == cusip


def test_windows_unicode_certificate_path_preserves_trust_bundle(tmp_path, monkeypatch):
    import os

    from style_rotation.data.etf import acquisition as module

    if os.name != "nt":
        pytest.skip("Windows libcurl path regression")
    source = tmp_path / "证书" / "cacert.pem"
    source.parent.mkdir()
    source.write_bytes(b"unchanged certificate bytes")
    monkeypatch.setattr(module.certifi, "where", lambda: str(source))
    monkeypatch.setattr(module.tempfile, "gettempdir", lambda: str(tmp_path))
    module._curl_ca_bundle.cache_clear()
    try:
        copied = module._curl_ca_bundle()
        assert copied.isascii()
        assert module.Path(copied).read_bytes() == source.read_bytes()
    finally:
        module._curl_ca_bundle.cache_clear()


def test_yahoo_transient_retry_preserves_verified_session_and_exact_response(monkeypatch):
    import json
    from types import SimpleNamespace

    from style_rotation.data.etf import acquisition as module

    body = json.dumps({"chart": {"error": None, "result": [{"timestamp": [1789128000]}]}}).encode()
    options = []
    calls = []

    class Session:
        def __init__(self, **kwargs):
            options.append(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def get(self, url, **kwargs):
            calls.append(url)
            if len(calls) == 1:
                raise module.CurlTimeout("transient timeout")
            return SimpleNamespace(content=body, status_code=200, headers={}, url=url)

    monkeypatch.setattr(module, "Session", Session)
    monkeypatch.setattr(module, "sleep", lambda _: None)
    result = module.DirectYahooChartAdapter().fetch("SPY", date(2026, 9, 11), date(2026, 9, 12))
    assert result.payload == body
    assert calls[0] == calls[1]
    assert options[0].get("verify", True) is True
    assert module.CurlOpt.CAINFO in options[0]["curl_options"]


@pytest.mark.parametrize(
    "as_of,weight,cusip,shares,excluded",
    [
        (date(2026, 9, 30), "0", "92892R108", "10", True),
        (date(2026, 10, 1), "0", "92892R108", "10", False),
        (date(2026, 9, 23), "0", "92892R108", "10", False),
        (date(2026, 9, 30), "0.01", "92892R108", "10", False),
        (date(2026, 9, 30), "0", "92892R109", "10", False),
        (date(2026, 9, 30), "0", "92892R108", "11", False),
    ],
)
def test_distribution_entitlement_is_not_an_index_addition(
    monkeypatch, as_of, weight, cusip, shares, excluded
):
    from style_rotation.data import current_membership as module

    payload, nasdaq, other = _payloads(as_of=as_of)
    _, rows = module._parse_state_street_rows(payload)
    parent = dict(
        rows[0], Name="CORTEVA INC", Ticker="CTVA", Identifier="22052L104", **{"Shares Held": "10"}
    )
    child = dict(
        rows[0],
        Name="VYLOR INC",
        Ticker="VYLR",
        Identifier=cusip,
        Weight=weight,
        **{"Shares Held": shares},
    )
    monkeypatch.setattr(
        module, "_parse_state_street_rows", lambda _: (as_of, (parent, *rows[1:], child))
    )
    other = other.replace(
        b"File Creation Time:",
        b"CTVA|Corteva Inc.|N|CTVA|N|100|N|CTVA\n"
        b"VYLR|Vylor Inc.|N|VYLR|N|100|N|VYLR\nFile Creation Time:",
    )
    result = module.parse_current_sp500_evidence(
        payload,
        nasdaq,
        other,
        target_session=as_of,
        knowledge_cutoff_at=datetime(2026, 10, 1, tzinfo=UTC),
    )
    assert ("VYLR" not in {c.yahoo_symbol for c in result.constituents}) == excluded
    if excluded:
        receipt = result.excluded_non_security_rows[-1]
        assert receipt["kind"] == "pre_regular_way_distribution_entitlement"
        assert receipt["parent_symbol"] == "CTVA"
        assert receipt["source_url"].startswith("https://www.sec.gov/")
