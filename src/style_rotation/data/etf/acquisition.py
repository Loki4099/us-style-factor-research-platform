from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import tempfile
import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from time import sleep
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import certifi
import yfinance as yf
import yfinance.cache as yf_cache  # type: ignore[import-untyped]
from curl_cffi import CurlOpt
from curl_cffi.requests import Response, Session
from curl_cffi.requests.exceptions import ConnectionError as CurlConnectionError
from curl_cffi.requests.exceptions import Timeout as CurlTimeout
from curl_cffi.requests.session import HttpMethod

from style_rotation.data.providers.yahoo import YAHOO_DOWNLOAD_PARAMETERS

WRAPPER_VERSION = "1.5.2"
_YFINANCE_SESSION_LOCK = threading.Lock()
_CERTIFICATE_CACHE_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def _curl_ca_bundle() -> str:
    """Keep TLS verification when Windows libcurl cannot open a Unicode path."""
    source = Path(certifi.where())
    if os.name != "nt" or str(source).isascii():
        return str(source)
    payload = source.read_bytes()
    directory = Path(tempfile.gettempdir()) / "migratory-bird-certificates"
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (hashlib.sha256(payload).hexdigest() + ".pem")
    if not str(target).isascii():
        raise RuntimeError("curl_certificate_cache_requires_ascii_path")
    with _CERTIFICATE_CACHE_LOCK:
        if not target.exists() or target.read_bytes() != payload:
            target.write_bytes(payload)
    return str(target)


def utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class CapturedRaw:
    payload: bytes
    requested_at: datetime
    fetched_at: datetime
    final_url: str
    status_code: int
    response_headers: dict[str, str]
    row_count: int
    first_date: str
    last_date: str
    actions: dict[str, int]
    http_responses: tuple[dict[str, Any], ...]


class CapturingYFinanceAdapter:
    """Run the frozen yfinance call and retain the exact Yahoo chart response bytes."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 45.0,
        required_wrapper_version: str | None = WRAPPER_VERSION,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        cache_root = Path(
            os.environ.get(
                "MIGRATORY_BIRD_YFINANCE_CACHE",
                str(Path(tempfile.gettempdir()) / "migratory-bird-yfinance-cache"),
            )
        ).resolve()
        cache_root.mkdir(parents=True, exist_ok=True)
        # yfinance otherwise chooses a user cache that can resolve into an
        # inaccessible OneDrive/Windows path in the service process.
        yf_cache.set_cache_location(str(cache_root))
        installed = importlib.metadata.version("yfinance")
        self.wrapper_version = installed
        if required_wrapper_version is not None and installed != required_wrapper_version:
            raise RuntimeError(
                f"WP1 requires yfinance {required_wrapper_version}, found {installed}"
            )

    def fetch(self, symbol: str, start: date, end_exclusive: date) -> CapturedRaw:
        if start >= end_exclusive:
            raise ValueError("start must precede exclusive end")
        session = _CaptureSession(symbol)
        requested_at = utc_now()
        parameters = capturing_request_parameters(
            symbol,
            start,
            end_exclusive,
            self.timeout_seconds,
        )
        # YfData is a process singleton whose session is replaced by each call.
        # Serialize calls so one symbol can never capture another symbol's bytes.
        with _YFINANCE_SESSION_LOCK:
            frame = yf.download(**parameters, session=session)
        fetched_at = utc_now()
        captures = session.chart_responses
        usable = [
            item
            for item in captures
            if item["status_code"] == 200
            and item["payload"]
            and "period1=" in item["url"]
            and "period2=" in item["url"]
        ]
        if frame is None or frame.empty:
            raise RetryableAcquisitionError(f"yfinance returned no rows for {symbol}")
        if not usable:
            raise RetryableAcquisitionError(
                f"yfinance did not expose a successful raw chart response for {symbol}"
            )
        selected = usable[-1]
        parsed = inspect_chart_payload(selected["payload"], symbol)
        http_responses = tuple(
            {
                "ordinal": index,
                "url": item["url"],
                "status_code": item["status_code"],
                "sha256": hashlib.sha256(item["payload"]).hexdigest(),
                "size_bytes": len(item["payload"]),
            }
            for index, item in enumerate(captures)
        )
        return CapturedRaw(
            payload=selected["payload"],
            requested_at=requested_at,
            fetched_at=fetched_at,
            final_url=selected["url"],
            status_code=selected["status_code"],
            response_headers=selected["headers"],
            row_count=parsed["row_count"],
            first_date=parsed["first_date"],
            last_date=parsed["last_date"],
            actions=parsed["actions"],
            http_responses=http_responses,
        )


class DirectYahooChartAdapter:
    """Capture Yahoo Chart JSON directly for parallel current-data refreshes."""

    wrapper_version = "direct-chart-v8"

    def __init__(self, *, timeout_seconds: float = 45.0) -> None:
        self.timeout_seconds = timeout_seconds

    def fetch(self, symbol: str, start: date, end_exclusive: date) -> CapturedRaw:
        if start >= end_exclusive:
            raise ValueError("start must precede exclusive end")
        period1 = int(datetime.combine(start, datetime.min.time(), tzinfo=UTC).timestamp())
        period2 = int(datetime.combine(end_exclusive, datetime.min.time(), tzinfo=UTC).timestamp())
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}"
            f"?period1={period1}&period2={period2}&interval=1d"
            "&events=div%2Csplits%2CcapitalGains&includeAdjustedClose=true"
        )
        requested_at = utc_now()
        with Session(
            impersonate="chrome", curl_options={CurlOpt.CAINFO: _curl_ca_bundle()}
        ) as session:
            for attempt in range(3):
                try:
                    response = session.get(url, timeout=self.timeout_seconds)
                    break
                except (CurlConnectionError, CurlTimeout):
                    if attempt == 2:
                        raise
                    sleep(2**attempt)
        fetched_at = utc_now()
        payload = bytes(response.content)
        if response.status_code != 200:
            raise RetryableAcquisitionError(
                f"Yahoo chart returned HTTP {response.status_code} for {symbol}"
            )
        parsed = inspect_chart_payload(payload, symbol)
        headers = {
            key.lower(): value
            for key, value in response.headers.items()
            if key.lower() in {"content-type", "etag", "last-modified", "date"}
        }
        return CapturedRaw(
            payload=payload,
            requested_at=requested_at,
            fetched_at=fetched_at,
            final_url=str(response.url),
            status_code=int(response.status_code),
            response_headers=headers,
            row_count=parsed["row_count"],
            first_date=parsed["first_date"],
            last_date=parsed["last_date"],
            actions=parsed["actions"],
            http_responses=(
                {
                    "ordinal": 0,
                    "url": str(response.url),
                    "status_code": int(response.status_code),
                    "sha256": hashlib.sha256(payload).hexdigest(),
                    "size_bytes": len(payload),
                },
            ),
        )


class _CaptureSession(Session[Response]):
    def __init__(self, symbol: str) -> None:
        super().__init__(impersonate="chrome", curl_options={CurlOpt.CAINFO: _curl_ca_bundle()})
        self._symbol = symbol
        self.chart_responses: list[dict[str, Any]] = []

    def request(self, method: HttpMethod, url: str, *args: Any, **kwargs: Any) -> Response:
        response = super().request(method, url, *args, **kwargs)
        if not isinstance(response, Response):
            raise TypeError("capture session requires a synchronous HTTP response")
        response_url = str(response.url)
        if "/v8/finance/chart/" in response_url and self._symbol in response_url:
            headers = {
                key.lower(): value
                for key, value in response.headers.items()
                if key.lower() in {"content-type", "etag", "last-modified", "date"}
            }
            self.chart_responses.append(
                {
                    "url": response_url,
                    "status_code": int(response.status_code),
                    "headers": headers,
                    "payload": bytes(response.content),
                }
            )
        return response


class RetryableAcquisitionError(RuntimeError):
    pass


def capturing_request_parameters(
    symbol: str,
    start: date,
    end_exclusive: date,
    timeout_seconds: float = 45.0,
) -> dict[str, Any]:
    if start >= end_exclusive:
        raise ValueError("start must precede exclusive end")
    return {
        **YAHOO_DOWNLOAD_PARAMETERS,
        "tickers": symbol,
        "start": start.isoformat(),
        "end": end_exclusive.isoformat(),
        "timeout": timeout_seconds,
    }


def inspect_chart_payload(payload: bytes, symbol: str) -> dict[str, Any]:
    try:
        document = json.loads(payload)
        if document["chart"].get("error") is not None:
            raise RetryableAcquisitionError(f"Yahoo chart error for {symbol}")
        result = document["chart"]["result"][0]
        timestamps = result["timestamp"]
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
        raise RetryableAcquisitionError(f"invalid Yahoo chart payload for {symbol}") from error
    if not timestamps:
        raise RetryableAcquisitionError(f"empty Yahoo chart payload for {symbol}")
    exchange_timezone = result.get("meta", {}).get("exchangeTimezoneName", "America/New_York")
    timezone = ZoneInfo(exchange_timezone)
    dates = [datetime.fromtimestamp(value, timezone).date().isoformat() for value in timestamps]
    events = result.get("events", {})
    return {
        "row_count": len(timestamps),
        "first_date": min(dates),
        "last_date": max(dates),
        "actions": {
            "dividends": len(events.get("dividends", {})),
            "capital_gains": len(events.get("capitalGains", {})),
            "splits": len(events.get("splits", {})),
        },
    }
