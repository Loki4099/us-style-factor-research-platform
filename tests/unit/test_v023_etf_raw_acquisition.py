from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from style_rotation.v023.etf_manifest import load_exact20_etf_manifest
from style_rotation.v023.etf_raw_acquisition import (
    CapturedRaw,
    PortableExact20Acquirer,
    RetryableAcquisitionError,
    inspect_chart_payload,
    verify_exact20_raw_batch,
)

MANIFEST = Path("v0.23/manifests/us_etf_exact20_v1.json")
NOW = datetime(2026, 8, 24, 1, 2, 3, tzinfo=UTC)


def _payload(symbol: str, revision: int = 1) -> bytes:
    return json.dumps(
        {
            "chart": {
                "result": [
                    {
                        "meta": {
                            "symbol": symbol,
                            "exchangeTimezoneName": "America/New_York",
                            "revision": revision,
                        },
                        "timestamp": [946900800, 1782864000],
                        "events": {
                            "dividends": {"1": {"amount": 1.0}},
                            "capitalGains": {},
                            "splits": {"2": {"numerator": 2, "denominator": 1}},
                        },
                        "indicators": {"quote": [{"close": [1.0, 2.0]}]},
                    }
                ],
                "error": None,
            }
        },
        separators=(",", ":"),
    ).encode()


class FakeAdapter:
    calls: dict[str, int] = {}
    fail_once: set[str] = set()
    fail_always: set[str] = set()
    capture_time: datetime = NOW

    def fetch(self, symbol: str, *_args: Any) -> CapturedRaw:
        count = self.calls.get(symbol, 0) + 1
        self.calls[symbol] = count
        if symbol in self.fail_always or (symbol in self.fail_once and count == 1):
            raise RetryableAcquisitionError(f"retry {symbol}")
        payload = _payload(symbol)
        parsed = inspect_chart_payload(payload, symbol)
        return CapturedRaw(
            payload=payload,
            requested_at=self.capture_time,
            fetched_at=self.capture_time,
            final_url=(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
                "?period1=631170000&period2=1782878400"
            ),
            status_code=200,
            response_headers={"content-type": "application/json"},
            row_count=parsed["row_count"],
            first_date=parsed["first_date"],
            last_date=parsed["last_date"],
            actions=parsed["actions"],
            http_responses=(
                {
                    "ordinal": 0,
                    "status_code": 200,
                    "sha256": "a" * 64,
                    "size_bytes": len(payload),
                    "url": f"https://example.test/{symbol}",
                },
            ),
        )


def _acquirer(tmp_path: Path, **kwargs: Any) -> PortableExact20Acquirer:
    FakeAdapter.calls = {}
    FakeAdapter.fail_once = set()
    FakeAdapter.fail_always = set()
    FakeAdapter.capture_time = NOW
    return PortableExact20Acquirer(
        load_exact20_etf_manifest(MANIFEST),
        tmp_path,
        adapter_factory=FakeAdapter,
        max_workers=2,
        backoff_seconds=0,
        sleep=lambda _seconds: None,
        clock=lambda: NOW,
        **kwargs,
    )


def test_dry_run_and_partial_never_reserve_formal_batch(tmp_path: Path) -> None:
    acquirer = _acquirer(tmp_path)
    plan = acquirer.plan(limit=1)
    assert plan["formal_key_reserved"] is False
    assert plan["network_requested"] is False
    assert not list(tmp_path.iterdir())

    result = acquirer.run(limit=1)
    assert result["complete"] is False
    assert result["success_count"] == 1
    assert not list(tmp_path.glob("batch.v*.json"))


def test_retry_resume_and_idempotent_complete_batch(tmp_path: Path) -> None:
    acquirer = _acquirer(tmp_path, max_attempts=2)
    FakeAdapter.fail_once = {"SPY"}
    first = acquirer.run()
    assert first["complete"] is True
    assert first["success_count"] == 20
    ledger = json.loads((tmp_path / "staging-ledger.json").read_text())
    assert [item["status"] for item in ledger["assets"]["SPY"]["attempts"]] == [
        "retryable_failure",
        "success",
    ]
    assert len(list(tmp_path.glob("payloads/*/*.json"))) == 20
    before_calls = dict(FakeAdapter.calls)
    second = acquirer.run()
    assert second["formal_batch"]["batch_fingerprint"] == first["formal_batch"]["batch_fingerprint"]
    assert FakeAdapter.calls == before_calls
    assert len(list(tmp_path.glob("batch.v*.json"))) == 1
    verified = verify_exact20_raw_batch(tmp_path, load_exact20_etf_manifest(MANIFEST))
    assert verified["success_count"] == 20
    assert verified["batch_fingerprint"] == first["formal_batch"]["batch_fingerprint"]


def test_terminal_failure_preserves_successes_without_formal_key(tmp_path: Path) -> None:
    acquirer = _acquirer(tmp_path, max_attempts=2)
    FakeAdapter.fail_always = {"RSP"}
    result = acquirer.run()
    assert result["complete"] is False
    assert result["success_count"] == 19
    assert result["statuses"]["RSP"] == "terminal_failure"
    assert not list(tmp_path.glob("batch.v*.json"))

    FakeAdapter.fail_always = set()
    resumed = acquirer.run()
    assert resumed["complete"] is True
    ledger = json.loads((tmp_path / "staging-ledger.json").read_text())
    attempts = ledger["assets"]["RSP"]["attempts"]
    assert [item["attempt_ordinal"] for item in attempts] == [1, 2, 3]
    assert [item["status"] for item in attempts] == [
        "retryable_failure",
        "terminal_failure",
        "success",
    ]


def test_same_payload_in_new_directory_has_same_batch_fingerprint(tmp_path: Path) -> None:
    first_acquirer = _acquirer(tmp_path / "first")
    first = first_acquirer.run()
    second_acquirer = _acquirer(tmp_path / "second")
    FakeAdapter.capture_time = datetime(2026, 8, 24, 2, 3, 4, tzinfo=UTC)
    second = second_acquirer.run()
    assert first["formal_batch"]["snapshot_records"] != second["formal_batch"]["snapshot_records"]
    assert first["formal_batch"]["batch_fingerprint"] == second["formal_batch"]["batch_fingerprint"]


def test_raw_chart_inspection_counts_actions() -> None:
    parsed = inspect_chart_payload(_payload("QQQ"), "QQQ")
    assert parsed["row_count"] == 2
    assert parsed["actions"] == {"dividends": 1, "capital_gains": 0, "splits": 1}
