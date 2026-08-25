from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from style_rotation.v023.etf_canonical import (
    Exact20CanonicalBuilder,
    parse_yahoo_chart_snapshot,
    reconcile_formal_old_five,
    verify_canonical_artifact,
)
from style_rotation.v023.etf_manifest import load_exact20_etf_manifest

MANIFEST_PATH = Path("v0.23/manifests/us_etf_exact20_v1.json")
RAW_ARTIFACT = Path("v0.23/artifacts/etf_exact20_raw_wp1")
CANONICAL_ARTIFACT = Path("v0.23/artifacts/etf_exact20_canonical_wp2")
FORMAL_OLD_FIVE = Path("artifacts/etf_exact20_formal_exports/v023_wp2_formal_old5.readonly.csv")


def _epoch(year: int, month: int, day: int) -> int:
    return int(datetime(year, month, day, 14, 30, tzinfo=UTC).timestamp())


def _payload(
    symbol: str,
    *,
    split_numerator: int = 2,
    split_denominator: int = 1,
) -> bytes:
    first = _epoch(2020, 1, 2)
    second = _epoch(2020, 1, 3)
    third = _epoch(2020, 1, 6)
    return json.dumps(
        {
            "chart": {
                "result": [
                    {
                        "meta": {
                            "symbol": symbol,
                            "currency": "USD",
                            "exchangeTimezoneName": "America/New_York",
                        },
                        "timestamp": [first, second, third],
                        "events": {
                            "dividends": {str(second): {"date": second, "amount": 1.0}},
                            "capitalGains": {str(third): {"date": third, "amount": 0.5}},
                            "splits": {
                                str(second): {
                                    "date": second,
                                    "numerator": split_numerator,
                                    "denominator": split_denominator,
                                    "splitRatio": (f"{split_numerator}:{split_denominator}"),
                                }
                            },
                        },
                        "indicators": {
                            "quote": [
                                {
                                    "open": [50, 50, 51],
                                    "high": [51, 51, 52],
                                    "low": [49, 49, 50],
                                    "close": [50, 50, 51],
                                    "volume": [200, 400, 300],
                                }
                            ],
                            "adjclose": [{"adjclose": [48, 49, 50.5]}],
                        },
                    }
                ],
                "error": None,
            }
        },
        separators=(",", ":"),
    ).encode()


def _parse(payload: bytes, symbol: str = "TEST") -> Any:
    return parse_yahoo_chart_snapshot(
        payload,
        symbol=symbol,
        security_id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        payload_sha256=hashlib.sha256(payload).hexdigest(),
    )


def test_split_reconstructs_contemporaneous_raw_and_does_not_double_count_tri() -> None:
    parsed = _parse(_payload("TEST"))
    before, effective, after = parsed.rows
    assert before["provider_split_normalized_ohlcv"]["close"] == "50"
    assert before["raw_as_traded_ohlcv"]["close"] == "100"
    assert before["raw_as_traded_ohlcv"]["volume"] == "100"
    assert before["raw_as_traded_reconstruction"]["future_cumulative_split_factor"] == "2"
    assert effective["raw_as_traded_ohlcv"] == effective["split_adjusted_ohlcv"]
    assert effective["split_event"] == {
        "ratio": "2",
        "kind": "split",
        "applied_to_total_return": False,
    }
    assert effective["period_total_return"] == "0.02"
    assert after["cash_distributions"]["capital_gain"] == "0.5"


def test_reverse_split_direction_and_volume_resolution_are_explicit() -> None:
    parsed = _parse(_payload("TEST", split_numerator=1, split_denominator=2))
    before, effective, _after = parsed.rows
    assert before["raw_as_traded_ohlcv"]["close"] == "25"
    assert before["raw_as_traded_ohlcv"]["volume"] == "400"
    assert before["raw_as_traded_reconstruction"]["future_cumulative_split_factor"] == "0.5"
    assert effective["split_event"]["kind"] == "reverse_split"


def test_missing_bar_is_not_filled_and_breaks_tri_chain() -> None:
    document = json.loads(_payload("TEST"))
    document["chart"]["result"][0]["indicators"]["quote"][0]["close"][1] = None
    payload = json.dumps(document, separators=(",", ":")).encode()
    parsed = _parse(payload)
    assert [row["session_date"] for row in parsed.rows] == [
        "2020-01-02",
        "2020-01-06",
    ]
    assert parsed.rows[-1]["total_return_index"] is None
    assert parsed.findings[0]["resolution"] == ("preserved_as_missing_no_canonical_row_no_fill")


@pytest.mark.parametrize(
    ("symbol", "before_date", "ratio"),
    [
        ("QQQ", "2000-03-17", "2"),
        ("RSP", "2006-04-26", "4"),
        ("XLF", "2016-09-16", "1.231"),
    ],
)
def test_frozen_raw_split_golden_direction(symbol: str, before_date: str, ratio: str) -> None:
    batch = json.loads((RAW_ARTIFACT / "batch.v1.json").read_text())
    record = next(
        item
        for item in batch["snapshot_records"]
        if item["snapshot_identity"]["provider_symbol"] == symbol
    )
    payload = (RAW_ARTIFACT / record["payload_path"]).read_bytes()
    parsed = parse_yahoo_chart_snapshot(
        payload,
        symbol=symbol,
        security_id=record["snapshot_identity"]["security_id"],
        payload_sha256=record["payload_sha256"],
    )
    row = next(item for item in parsed.rows if item["session_date"] == before_date)
    assert row["raw_as_traded_reconstruction"]["future_cumulative_split_factor"] == ratio


def test_builder_is_deterministic_and_rejects_invalidated_input(tmp_path: Path) -> None:
    manifest = load_exact20_etf_manifest(MANIFEST_PATH)
    raw = tmp_path / "raw"
    records = []
    for member in manifest.members:
        payload = _payload(member.symbol)
        digest = hashlib.sha256(payload).hexdigest()
        relative = Path("payloads") / member.symbol / f"{digest}.json"
        (raw / relative).parent.mkdir(parents=True, exist_ok=True)
        (raw / relative).write_bytes(payload)
        records.append(
            {
                "snapshot_identity": {
                    "provider_symbol": member.symbol,
                    "security_id": str(member.security_id),
                    "payload_hash": digest,
                },
                "payload_path": relative.as_posix(),
                "payload_sha256": digest,
            }
        )
    batch = {
        "manifest_fingerprint": manifest.fingerprint,
        "batch_fingerprint": "b" * 64,
        "snapshot_records": records,
    }
    (raw / "batch.v1.json").write_text(json.dumps(batch))
    first = Exact20CanonicalBuilder(
        raw_artifact=raw, output=tmp_path / "first", manifest=manifest
    ).build()
    second = Exact20CanonicalBuilder(
        raw_artifact=raw, output=tmp_path / "second", manifest=manifest
    ).build()
    assert first["built_at"] != ""
    assert first["dataset_fingerprint"] == second["dataset_fingerprint"]
    verified = verify_canonical_artifact(
        tmp_path / "first", manifest=manifest, raw_batch_fingerprint="b" * 64
    )
    assert verified["row_count"] == 60

    batch["snapshot_records"][0]["payload_path"] = "invalidated/payloads/SPY/forbidden.json"
    (raw / "batch.v1.json").write_text(json.dumps(batch))
    with pytest.raises(ValueError, match="not an active payload"):
        Exact20CanonicalBuilder(
            raw_artifact=raw, output=tmp_path / "forbidden", manifest=manifest
        ).build()


def test_formal_old_five_raw_actions_and_pnl_have_resolutions() -> None:
    report = reconcile_formal_old_five(
        CANONICAL_ARTIFACT,
        FORMAL_OLD_FIVE,
    )
    assert report["overlap_rows"] == 27035
    assert report["unresolved_difference_count"] == 0
    for symbol in report["symbols"]:
        assert symbol["overlap_rows"] == 5407
        assert not {
            "open_raw",
            "high_raw",
            "low_raw",
            "close_raw",
            "volume_raw",
            "cash_dividend",
            "capital_gain_distribution",
            "split_ratio",
        }.intersection(symbol["difference_counts"])
        assert any("representative_pnl" in key for key in symbol["resolution_keys"])
