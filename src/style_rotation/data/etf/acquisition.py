from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import quote
from zoneinfo import ZoneInfo

import yfinance as yf
import yfinance.cache as yf_cache  # type: ignore[import-untyped]
from curl_cffi.requests import Response, Session
from curl_cffi.requests.session import HttpMethod

from style_rotation.catalog.asset_repository import ResearchAssetCollection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.providers.yahoo import YAHOO_DOWNLOAD_PARAMETERS

START = date(1990, 1, 1)
END_EXCLUSIVE = date(2026, 7, 1)
WRAPPER_VERSION = "1.5.2"
PARSER_VERSION = "yahoo-chart-v8-raw-audit-v1"
FORMAL_BATCH_KEY = "us_etf_exact20_yahoo_raw"
STAGING_KEY_PREFIX = "staging.us_etf_exact20_yahoo_raw"
USAGE_LICENSE_EVIDENCE = {
    "usage_scope": "personal/internal research",
    "yfinance_notice": "https://ranaroussi.github.io/yfinance/index.html",
    "download_api": "https://ranaroussi.github.io/yfinance/reference/api/yfinance.download.html",
    "provider_terms": "https://legal.yahoo.com/us/en/yahoo/terms/product-atos/apiforydn/index.html",
}
TerminalStatus = Literal["success", "retryable_failure", "terminal_failure"]
_YFINANCE_SESSION_LOCK = threading.Lock()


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


class RawAdapter(Protocol):
    def fetch(self, symbol: str, start: date, end_exclusive: date) -> CapturedRaw: ...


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
        with Session(impersonate="chrome") as session:
            response = session.get(url, timeout=self.timeout_seconds)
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
        super().__init__(impersonate="chrome")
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


def frozen_request_parameters(symbol: str, timeout_seconds: float = 45.0) -> dict[str, Any]:
    return capturing_request_parameters(symbol, START, END_EXCLUSIVE, timeout_seconds)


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


class PortableExact20Acquirer:
    def __init__(
        self,
        asset_collection: ResearchAssetCollection,
        output: Path,
        *,
        adapter_factory: Callable[[], RawAdapter] = CapturingYFinanceAdapter,
        max_attempts: int = 3,
        max_workers: int = 4,
        backoff_seconds: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        if not 1 <= max_workers <= 8:
            raise ValueError("max_workers must be between 1 and 8")
        self.asset_collection = asset_collection
        self.output = output
        self.adapter_factory = adapter_factory
        self.max_attempts = max_attempts
        self.max_workers = max_workers
        self.backoff_seconds = backoff_seconds
        self.sleep = sleep
        self.clock = clock
        self._lock = threading.Lock()

    def plan(self, *, limit: int | None = None) -> dict[str, Any]:
        symbols = [member.provider_symbol for member in self.asset_collection.members]
        if limit is not None:
            if limit < 1:
                raise ValueError("limit must be positive")
            symbols = symbols[:limit]
        return {
            "mode": "dry_run",
            "staging_key": f"{STAGING_KEY_PREFIX}.{self.asset_collection.fingerprint[:16]}",
            "asset_collection_fingerprint": self.asset_collection.fingerprint,
            "symbols": symbols,
            "formal_key_reserved": False,
            "network_requested": False,
        }

    def run(self, *, limit: int | None = None) -> dict[str, Any]:
        if limit is not None and limit < 1:
            raise ValueError("limit must be positive")
        selected = list(
            self.asset_collection.members
            if limit is None
            else self.asset_collection.members[:limit]
        )
        state = self._load_or_initialize_state()
        pending = [
            member for member in selected if not self._valid_success(state, member.provider_symbol)
        ]
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            futures = {
                pool.submit(
                    self._acquire_member,
                    member,
                    state["assets"].get(member.provider_symbol),
                ): member.provider_symbol
                for member in pending
            }
            for future in as_completed(futures):
                symbol = futures[future]
                result = future.result()
                with self._lock:
                    state["assets"][symbol] = result
                    state["updated_at"] = self.clock().isoformat()
                    self._write_json(self.output / "staging-ledger.json", state)
        complete = all(
            self._valid_success(state, member.provider_symbol)
            for member in self.asset_collection.members
        )
        if not complete:
            return self._summary(state, formal_batch=None)
        batch = self._publish_complete_batch(state)
        return self._summary(state, formal_batch=batch)

    def _load_or_initialize_state(self) -> dict[str, Any]:
        path = self.output / "staging-ledger.json"
        if path.exists():
            state = _json_object(path)
            if state["asset_collection_fingerprint"] != self.asset_collection.fingerprint:
                raise ValueError("staging ledger belongs to a different exact-20 asset collection")
            if state["request_parameters"] != frozen_request_parameters("{symbol}"):
                raise ValueError("staging ledger request contract mismatch")
            return state
        self.output.mkdir(parents=True, exist_ok=True)
        state = {
            "contract_version": "v0.24.etf_exact20_raw_staging.v1",
            "staging_key": f"{STAGING_KEY_PREFIX}.{self.asset_collection.fingerprint[:16]}",
            "asset_collection_key": self.asset_collection.collection_key,
            "asset_collection_fingerprint": self.asset_collection.fingerprint,
            "provider": "yahoo_yfinance",
            "wrapper_version": WRAPPER_VERSION,
            "parser_version": PARSER_VERSION,
            "request_parameters": frozen_request_parameters("{symbol}"),
            "created_at": self.clock().isoformat(),
            "updated_at": self.clock().isoformat(),
            "assets": {},
        }
        self._write_json(path, state)
        return state

    def _valid_success(self, state: dict[str, Any], symbol: str) -> bool:
        item = state["assets"].get(symbol)
        if not item or item.get("terminal_status") != "success":
            return False
        snapshot = item["snapshot"]
        payload_path = self.output / snapshot["payload_path"]
        complete_coverage = (
            snapshot.get("row_count", 0) > 1
            and snapshot.get("last_date") == "2026-06-30"
            and "period1=" in snapshot.get("final_url", "")
            and "period2=" in snapshot.get("final_url", "")
        )
        return (
            complete_coverage
            and payload_path.is_file()
            and (
                hashlib.sha256(payload_path.read_bytes()).hexdigest() == snapshot["payload_sha256"]
            )
        )

    def _acquire_member(
        self, member: Any, previous: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        attempts: list[dict[str, Any]] = list((previous or {}).get("attempts", []))
        first_ordinal = len(attempts) + 1
        for offset in range(self.max_attempts):
            ordinal = first_ordinal + offset
            started = self.clock()
            try:
                captured = self.adapter_factory().fetch(
                    member.provider_symbol,
                    START,
                    END_EXCLUSIVE,
                )
                snapshot = self._persist_snapshot(member, captured)
                attempts.append(
                    {
                        "attempt_ordinal": ordinal,
                        "requested_at": captured.requested_at.isoformat(),
                        "completed_at": captured.fetched_at.isoformat(),
                        "status": "success",
                        "http_responses": list(captured.http_responses),
                    }
                )
                return {
                    "symbol": member.provider_symbol,
                    "security_sid": str(member.security_sid),
                    "terminal_status": "success",
                    "attempts": attempts,
                    "snapshot": snapshot,
                }
            except Exception as error:
                retryable = _is_retryable(error)
                terminal = not retryable or offset == self.max_attempts - 1
                attempts.append(
                    {
                        "attempt_ordinal": ordinal,
                        "requested_at": started.isoformat(),
                        "completed_at": self.clock().isoformat(),
                        "status": "terminal_failure" if terminal else "retryable_failure",
                        "error_type": type(error).__name__,
                        "error": str(error)[:500],
                    }
                )
                if terminal:
                    return {
                        "symbol": member.provider_symbol,
                        "security_sid": str(member.security_sid),
                        "terminal_status": "terminal_failure",
                        "attempts": attempts,
                    }
                self.sleep(self.backoff_seconds * (2**offset))
        raise AssertionError("finite retry loop did not terminate")

    def _persist_snapshot(self, member: Any, captured: CapturedRaw) -> dict[str, Any]:
        digest = hashlib.sha256(captured.payload).hexdigest()
        relative = Path("payloads") / member.provider_symbol / f"{digest}.json"
        path = self.output / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_bytes() != captured.payload:
            raise RuntimeError("SHA-256 collision while preserving raw payload")
        if not path.exists():
            self._write_bytes(path, captured.payload)
        return {
            "snapshot_identity": {
                "security_sid": str(member.security_sid),
                "listing_sid": str(member.listing_sid),
                "provider_symbol": member.provider_symbol,
                "start": START.isoformat(),
                "end_exclusive": END_EXCLUSIVE.isoformat(),
                "request_parameters": frozen_request_parameters(member.provider_symbol),
                "wrapper_version": WRAPPER_VERSION,
                "payload_hash": digest,
            },
            "payload_path": relative.as_posix(),
            "payload_sha256": digest,
            "raw_size_bytes": len(captured.payload),
            "media_type": "application/json",
            "requested_at": captured.requested_at.isoformat(),
            "fetched_at": captured.fetched_at.isoformat(),
            "final_url": captured.final_url,
            "status_code": captured.status_code,
            "response_headers": captured.response_headers,
            "parser_version": PARSER_VERSION,
            "row_count": captured.row_count,
            "first_date": captured.first_date,
            "last_date": captured.last_date,
            "actions": captured.actions,
        }

    def _publish_complete_batch(self, state: dict[str, Any]) -> dict[str, Any]:
        snapshots = [
            state["assets"][member.provider_symbol]["snapshot"]
            for member in self.asset_collection.members
        ]
        stable_snapshots = [
            {
                "snapshot_identity": snapshot["snapshot_identity"],
                "payload_path": snapshot["payload_path"],
                "payload_sha256": snapshot["payload_sha256"],
                "raw_size_bytes": snapshot["raw_size_bytes"],
                "media_type": snapshot["media_type"],
                "parser_version": snapshot["parser_version"],
                "row_count": snapshot["row_count"],
                "first_date": snapshot["first_date"],
                "last_date": snapshot["last_date"],
                "actions": snapshot["actions"],
            }
            for snapshot in snapshots
        ]
        semantic = {
            "contract_version": "v0.24.etf_exact20_raw_batch.v1",
            "artifact_key": FORMAL_BATCH_KEY,
            "asset_collection_key": self.asset_collection.collection_key,
            "asset_collection_fingerprint": self.asset_collection.fingerprint,
            "member_count": 20,
            "provider": "yahoo_yfinance",
            "wrapper_version": WRAPPER_VERSION,
            "parser_version": PARSER_VERSION,
            "request_parameters": frozen_request_parameters("{symbol}"),
            "snapshots": stable_snapshots,
        }
        fingerprint = sha256_hexdigest(semantic)
        existing = sorted(self.output.glob("batch.v*.json"))
        for path in existing:
            document = _json_object(path)
            if document["batch_fingerprint"] == fingerprint:
                return document
        version = len(existing) + 1
        batch = {
            **semantic,
            "usage_license_evidence": USAGE_LICENSE_EVIDENCE,
            "snapshot_records": snapshots,
            "version_number": version,
            "batch_fingerprint": fingerprint,
            "terminal_status": "success",
            "published_at": self.clock().isoformat(),
            "attempt_ledger": "staging-ledger.json",
        }
        self._write_json(self.output / f"batch.v{version}.json", batch)
        return batch

    def _summary(
        self, state: dict[str, Any], *, formal_batch: dict[str, Any] | None
    ) -> dict[str, Any]:
        statuses = {
            member.provider_symbol: state["assets"]
            .get(member.provider_symbol, {})
            .get("terminal_status", "pending")
            for member in self.asset_collection.members
        }
        return {
            "asset_collection_fingerprint": self.asset_collection.fingerprint,
            "statuses": statuses,
            "success_count": sum(value == "success" for value in statuses.values()),
            "complete": formal_batch is not None,
            "formal_batch": formal_batch,
        }

    @staticmethod
    def _write_json(path: Path, value: Any) -> None:
        payload = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")
        PortableExact20Acquirer._write_bytes(path, payload)

    @staticmethod
    def _write_bytes(path: Path, payload: bytes) -> None:
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_bytes(payload)
        os.replace(temporary, path)


def _is_retryable(error: Exception) -> bool:
    if isinstance(error, (TimeoutError, ConnectionError, RetryableAcquisitionError)):
        return True
    name = type(error).__name__.lower()
    text_value = str(error).lower()
    return any(
        token in name or token in text_value
        for token in ("timeout", "rate", "429", "502", "503", "connection")
    )


def _json_object(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"expected JSON object: {path.name}")
    return document


def verify_exact20_raw_batch(
    output: Path, asset_collection: ResearchAssetCollection, *, version: int = 1
) -> dict[str, Any]:
    batch = json.loads((output / f"batch.v{version}.json").read_text(encoding="utf-8"))
    ledger = json.loads((output / batch["attempt_ledger"]).read_text(encoding="utf-8"))
    if batch["asset_collection_fingerprint"] != asset_collection.fingerprint:
        raise ValueError("batch/asset collection fingerprint mismatch")
    if batch["member_count"] != 20 or batch["terminal_status"] != "success":
        raise ValueError("batch is not an exact-20 terminal success")
    if batch.get("usage_license_evidence") != USAGE_LICENSE_EVIDENCE:
        raise ValueError("batch usage/license evidence is missing or changed")
    records = batch["snapshot_records"]
    stable_records = batch["snapshots"]
    if len(records) != 20 or len(stable_records) != 20:
        raise ValueError("batch does not contain exactly 20 snapshots")
    rows: list[dict[str, Any]] = []
    for member, record, stable in zip(
        asset_collection.members,
        records,
        stable_records,
        strict=True,
    ):
        identity = record["snapshot_identity"]
        if identity["security_sid"] != str(member.security_sid):
            raise ValueError(f"Security SID mismatch: {member.provider_symbol}")
        if identity["listing_sid"] != str(member.listing_sid):
            raise ValueError(f"Listing SID mismatch: {member.provider_symbol}")
        if identity["provider_symbol"] != member.provider_symbol:
            raise ValueError(f"provider symbol mismatch: {member.provider_symbol}")
        if identity["request_parameters"] != frozen_request_parameters(member.provider_symbol):
            raise ValueError(f"request parameter mismatch: {member.provider_symbol}")
        payload_path = output / record["payload_path"]
        payload = payload_path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        if digest != record["payload_sha256"] or digest != identity["payload_hash"]:
            raise ValueError(f"payload hash mismatch: {member.provider_symbol}")
        parsed = inspect_chart_payload(payload, member.provider_symbol)
        for field in ("row_count", "first_date", "last_date", "actions"):
            if parsed[field] != record[field]:
                raise ValueError(f"raw payload metadata mismatch: {member.provider_symbol}/{field}")
        if record["last_date"] != "2026-06-30" or record["row_count"] <= 1:
            raise ValueError(f"incomplete frozen coverage: {member.provider_symbol}")
        stable_expected = {
            key: record[key]
            for key in (
                "snapshot_identity",
                "payload_path",
                "payload_sha256",
                "raw_size_bytes",
                "media_type",
                "parser_version",
                "row_count",
                "first_date",
                "last_date",
                "actions",
            )
        }
        if stable != stable_expected:
            raise ValueError(f"stable snapshot projection mismatch: {member.provider_symbol}")
        asset_ledger = ledger["assets"][member.provider_symbol]
        if asset_ledger["terminal_status"] != "success" or not asset_ledger["attempts"]:
            raise ValueError(f"attempt ledger is incomplete: {member.provider_symbol}")
        rows.append(
            {
                "symbol": member.provider_symbol,
                "row_count": record["row_count"],
                "first_date": record["first_date"],
                "last_date": record["last_date"],
                "actions": record["actions"],
                "raw_size_bytes": record["raw_size_bytes"],
                "payload_sha256": digest,
                "attempt_count": len(asset_ledger["attempts"]),
            }
        )
    semantic = {
        key: batch[key]
        for key in (
            "contract_version",
            "artifact_key",
            "asset_collection_key",
            "asset_collection_fingerprint",
            "member_count",
            "provider",
            "wrapper_version",
            "parser_version",
            "request_parameters",
            "snapshots",
        )
    }
    recomputed = sha256_hexdigest(semantic)
    if recomputed != batch["batch_fingerprint"]:
        raise ValueError("batch fingerprint mismatch")
    return {
        "contract_version": "v0.24.etf_exact20_raw_verification.v1",
        "verified_at": utc_now().isoformat(),
        "offline": True,
        "member_count": 20,
        "success_count": 20,
        "asset_collection_fingerprint": asset_collection.fingerprint,
        "batch_fingerprint": recomputed,
        "batch_version": version,
        "total_rows": sum(item["row_count"] for item in rows),
        "total_raw_size_bytes": sum(item["raw_size_bytes"] for item in rows),
        "assets": rows,
    }
