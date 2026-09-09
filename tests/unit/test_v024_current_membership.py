from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from xml.sax.saxutils import escape

import pytest

from style_rotation.data.current_membership import parse_current_sp500_evidence


def _payloads(
    *, as_of: date = date(2026, 9, 2), count: int = 500
) -> tuple[bytes, bytes, bytes]:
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
        "ACT Symbol|Security Name|Exchange|CQS Symbol|ETF|Round Lot Size|"
        "Test Issue|NASDAQ Symbol"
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
            other_rows.append(
                f"{symbol}|Issuer {ordinal}|Z|{symbol}|N|100|N|{symbol}"
            )
        else:
            nasdaq_rows.append(
                f"{symbol}|Issuer {ordinal}|Q|N|N|100|N|N"
            )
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
