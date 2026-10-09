"""Auditable AkShare/Sina acquisition and v0.24 CN ETF cleaning.

AkShare is used for the reviewed decoder implementation, while this adapter
captures the two exact upstream responses before parsing them.  The resulting
canonical prices use MigratoryBird's own total-return coordinate; Sina's
adjustment series is action evidence, never a provider adjusted-price output.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.metadata
import json
import re
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pandas as pd
import py_mini_racer
from akshare.stock.cons import hk_js_decode

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.refresh.cleaning import build_total_return_panel
from style_rotation.data.refresh.planning import ProviderFetchRequest, ProviderRawResponse

_HISTORY_URL = "https://finance.sina.com.cn/realstock/company/{symbol}/hisdata_klc2/klc_kl.js"
_ACTION_URL = "https://finance.sina.com.cn/realstock/company/{symbol}/hfq.js"
_ACTION_DOCUMENT = re.compile(r"=\s*(\{.*?\})\s*(?:/\*|$)", re.DOTALL)


class AkshareSinaDailySeriesProvider:
    """Fetch exact Sina ETF history and corporate-action response bytes."""

    provider_key = "akshare_sina"

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._transport = transport
        self._timeout_seconds = timeout_seconds
        self.contract_fingerprint = sha256_hexdigest(
            {
                "provider": self.provider_key,
                "wrapper": "akshare",
                "wrapper_version": importlib.metadata.version("akshare"),
                "decoder_dependency": "mini-racer",
                "decoder_version": importlib.metadata.version("mini-racer"),
                "history_endpoint": _HISTORY_URL,
                "action_endpoint": _ACTION_URL,
                "range_semantics": "source_returns_full_history; publish_before_end_exclusive",
                "payload_semantics": "exact_sina_history_and_hfq_responses_in_audit_envelope",
            }
        )

    def fetch(self, request: ProviderFetchRequest) -> ProviderRawResponse:
        requested_at = datetime.now(UTC)
        symbol = request.provider_symbol.strip().lower()
        if not re.fullmatch(r"(?:sh|sz)\d{6}", symbol):
            raise ValueError("Sina ETF provider symbol must be SH/SZ plus six digits")
        history_url = _HISTORY_URL.format(symbol=symbol)
        action_url = _ACTION_URL.format(symbol=symbol)
        with httpx.Client(
            transport=self._transport,
            timeout=self._timeout_seconds,
            follow_redirects=True,
            headers={"User-Agent": "MigratoryBird/0.24 CN ETF production refresh"},
        ) as client:
            history = client.get(history_url)
            history.raise_for_status()
            actions = client.get(action_url)
            actions.raise_for_status()
        fetched_at = datetime.now(UTC)
        envelope = {
            "schema_version": "migratory_bird.akshare_sina_etf_snapshot.v1",
            "provider_symbol": symbol,
            "request": {
                "start": request.start.isoformat(),
                "end_exclusive": request.end_exclusive.isoformat(),
                "request_fingerprint": request.request_fingerprint,
            },
            "responses": {
                "history": _captured_response(history),
                "actions": _captured_response(actions),
            },
        }
        payload = json.dumps(
            envelope,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return ProviderRawResponse(
            payload=payload,
            requested_at=requested_at,
            fetched_at=fetched_at,
            as_of_at=fetched_at,
            response_metadata={
                "media_type": "application/json",
                "adapter": type(self).__name__,
                "history_url": str(history.url),
                "action_url": str(actions.url),
                "history_payload_sha256": hashlib.sha256(history.content).hexdigest(),
                "action_payload_sha256": hashlib.sha256(actions.content).hexdigest(),
                "akshare_version": importlib.metadata.version("akshare"),
                "mini_racer_version": importlib.metadata.version("mini-racer"),
                "refresh_request_fingerprint": request.request_fingerprint,
            },
            parser_version="akshare-sina-etf-history-hfq-v1",
        )


def clean_akshare_sina_payload(
    payload: bytes,
    *,
    symbol: str,
    listing_sid: str,
    security_sid: str,
    as_of_at: datetime,
    end_exclusive: date,
) -> pd.DataFrame:
    """Decode one captured Sina pair and apply the unique v0.24 price rules."""

    document = json.loads(payload)
    expected_symbol = symbol.strip().lower()
    if document.get("schema_version") != "migratory_bird.akshare_sina_etf_snapshot.v1":
        raise ValueError("Sina ETF snapshot schema is unsupported")
    if document.get("provider_symbol") != expected_symbol:
        raise ValueError("Sina ETF snapshot symbol differs from the Listing identifier")
    responses = document.get("responses")
    if not isinstance(responses, dict):
        raise ValueError("Sina ETF snapshot responses are missing")
    history_payload = _response_bytes(responses, "history")
    action_payload = _response_bytes(responses, "actions")
    history = _decode_history(history_payload)
    if "recent" in responses:
        history = merge_recent_sina(history, _response_bytes(responses, "recent"))
    actions = _decode_actions(action_payload)
    return _canonicalize_sina_frames(
        history,
        actions,
        payload_hash=hashlib.sha256(payload).hexdigest(),
        provider_symbol=expected_symbol,
        listing_sid=listing_sid,
        security_sid=security_sid,
        as_of_at=as_of_at,
        end_exclusive=end_exclusive,
    )


def _canonicalize_sina_frames(
    history: pd.DataFrame,
    actions: pd.DataFrame,
    *,
    payload_hash: str,
    provider_symbol: str,
    listing_sid: str,
    security_sid: str,
    as_of_at: datetime,
    end_exclusive: date,
) -> pd.DataFrame:
    rows = pd.merge_asof(
        history.sort_values("session_date"),
        actions.sort_values("effective_date"),
        left_on="session_date",
        right_on="effective_date",
        direction="backward",
    )
    if rows[["price_scale", "cash_offset"]].isna().any(axis=None):
        raise ValueError("Sina action history does not establish a price coordinate")
    rows = rows.loc[rows["session_date"] < pd.Timestamp(end_exclusive)].copy()
    if rows.empty:
        raise ValueError("Sina ETF snapshot contains no completed source rows")
    numeric_ohlc = rows[["open_raw", "high_raw", "low_raw", "close_raw"]]
    if numeric_ohlc.isna().any(axis=None) or (numeric_ohlc <= 0).any(axis=None):
        raise ValueError("Sina ETF history contains missing or nonpositive OHLC")
    if (rows["high_raw"] < numeric_ohlc[["open_raw", "close_raw"]].max(axis=1)).any() or (
        rows["low_raw"] > numeric_ohlc[["open_raw", "close_raw"]].min(axis=1)
    ).any():
        raise ValueError("Sina ETF history contains invalid OHLC geometry")
    if (rows["volume_raw"] < 0).any() or (rows["price_scale"] <= 0).any():
        raise ValueError("Sina ETF history contains invalid volume or split scale")
    rows["cash_dividend"] = rows["cash_offset"].diff().fillna(0.0)
    if (rows["cash_dividend"] < -1e-12).any():
        raise ValueError("Sina ETF cumulative cash action is not monotonic")
    rows["cash_dividend"] = rows["cash_dividend"].clip(lower=0.0)
    scale_ratio = rows["price_scale"] / rows["price_scale"].shift()
    rows["split_ratio"] = scale_ratio.where((scale_ratio - 1.0).abs() > 1e-12, 0.0).fillna(0.0)
    for field in ("open", "high", "low", "close"):
        rows[f"{field}_provider_split_normalized"] = rows[f"{field}_raw"] * rows["price_scale"]
    rows["volume_provider_split_normalized"] = rows["volume_raw"] / rows["price_scale"]
    rows["close_as_traded"] = rows["close_raw"]
    rows["capital_gain_distribution"] = 0.0
    rows["listing_sid"] = listing_sid
    rows["security_sid"] = security_sid
    rows["currency"] = "CNY"
    rows["source_as_of_at"] = as_of_at
    fingerprint_fields = (
        "session_date",
        "open_raw",
        "high_raw",
        "low_raw",
        "close_raw",
        "volume_raw",
        "price_scale",
        "cash_offset",
    )
    rows["source_row_fingerprint"] = [
        sha256_hexdigest(
            {
                "payload_sha256": payload_hash,
                "provider_symbol": provider_symbol,
                "values": tuple(map(str, values)),
            }
        )
        for values in rows[list(fingerprint_fields)].itertuples(index=False, name=None)
    ]
    from style_rotation.data.reviewed_actions import correct_canonical_actions

    rows, _ = correct_canonical_actions(rows)
    panel = rows.set_index(["listing_sid", "session_date"]).sort_index()
    canonical = build_total_return_panel(panel)
    canonical.attrs["cleaning_findings"] = ()
    return canonical


def _captured_response(response: httpx.Response) -> dict[str, object]:
    return {
        "url": str(response.url),
        "status_code": response.status_code,
        "headers": dict(response.headers),
        "payload_base64": base64.b64encode(response.content).decode("ascii"),
        "payload_sha256": hashlib.sha256(response.content).hexdigest(),
    }


def _response_bytes(responses: dict[str, Any], role: str) -> bytes:
    response = responses.get(role)
    if not isinstance(response, dict) or response.get("status_code") != 200:
        raise ValueError(f"Sina ETF {role} response is absent or unsuccessful")
    encoded = response.get("payload_base64")
    if not isinstance(encoded, str):
        raise ValueError(f"Sina ETF {role} payload is absent")
    raw = base64.b64decode(encoded, validate=True)
    if hashlib.sha256(raw).hexdigest() != response.get("payload_sha256"):
        raise ValueError(f"Sina ETF {role} payload hash differs")
    return raw


def _decode_history(payload: bytes) -> pd.DataFrame:
    text = payload.decode("utf-8")
    if "=" not in text or ";" not in text:
        raise ValueError("Sina ETF history response has an unknown wrapper")
    token = text.split("=", 1)[1].split(";", 1)[0].strip().replace('"', "")
    runtime = py_mini_racer.MiniRacer()
    runtime.eval(hk_js_decode)
    decoded = runtime.call("d", token)
    frame = pd.DataFrame(decoded)
    required = {"date", "open", "high", "low", "close", "volume"}
    if frame.empty or not required.issubset(frame.columns):
        raise ValueError("Sina ETF history decoded to an empty or unknown schema")
    frame = frame.rename(
        columns={
            "date": "session_date",
            "open": "open_raw",
            "high": "high_raw",
            "low": "low_raw",
            "close": "close_raw",
            "volume": "volume_raw",
        }
    )
    frame["session_date"] = (
        pd.to_datetime(frame["session_date"], errors="raise", utc=True)
        .dt.tz_convert("Asia/Shanghai")
        .dt.tz_localize(None)
        .dt.normalize()
    )
    numeric = ["open_raw", "high_raw", "low_raw", "close_raw", "volume_raw"]
    frame[numeric] = frame[numeric].apply(pd.to_numeric, errors="raise")
    frame = frame.sort_values("session_date", kind="mergesort")
    if frame["session_date"].duplicated().any():
        raise ValueError("Sina ETF history contains duplicate sessions")
    return frame[["session_date", *numeric]]


def _decode_actions(payload: bytes) -> pd.DataFrame:
    text = payload.decode("utf-8")
    match = _ACTION_DOCUMENT.search(text)
    if match is None:
        raise ValueError("Sina ETF action response has an unknown wrapper")
    document = json.loads(match.group(1))
    data = document.get("data")
    if not isinstance(data, list) or not data:
        raise ValueError("Sina ETF action response contains no coordinate base")
    frame = pd.DataFrame(data).rename(
        columns={"d": "effective_date", "s": "price_scale", "u": "cash_offset"}
    )
    required = ["effective_date", "price_scale", "cash_offset"]
    if not set(required).issubset(frame.columns):
        raise ValueError("Sina ETF action response has an unknown schema")
    frame["effective_date"] = pd.to_datetime(frame["effective_date"], errors="raise").dt.normalize()
    frame[["price_scale", "cash_offset"]] = frame[["price_scale", "cash_offset"]].apply(
        pd.to_numeric, errors="raise"
    )
    frame = frame.sort_values("effective_date", kind="mergesort")
    if frame["effective_date"].duplicated().any():
        raise ValueError("Sina ETF action response contains duplicate effective dates")
    return frame[required]


def merge_recent_sina(history: pd.DataFrame, payload: bytes) -> pd.DataFrame:
    """Append recent raw bars only after exact source-coordinate overlap checks."""
    import numpy as np

    match = re.search(r"=\s*\((\[.*\])\)\s*;?\s*$", payload.decode("utf-8"), re.DOTALL)
    if match is None:
        raise ValueError("sina_recent_envelope_invalid")
    records = json.loads(match.group(1))
    if not isinstance(records, list) or not records:
        raise ValueError("sina_recent_rows_absent")
    recent = pd.DataFrame(records).rename(
        columns={
            "day": "session_date",
            **{k: k + "_raw" for k in ("open", "high", "low", "close", "volume")},
        }
    )
    recent["session_date"] = pd.to_datetime(recent["session_date"], errors="raise").dt.normalize()
    fields = [k + "_raw" for k in ("open", "high", "low", "close", "volume")]
    for field in fields:
        recent[field] = pd.to_numeric(recent[field], errors="raise")
    if recent.session_date.duplicated().any():
        raise ValueError("sina_recent_duplicate_session")
    overlap = history.merge(recent, on="session_date", suffixes=("_history", "_recent"))
    if len(overlap) < 3:
        raise ValueError("sina_recent_insufficient_overlap")
    for field in fields:
        if not np.allclose(
            overlap[field + "_history"], overlap[field + "_recent"], rtol=1e-6, atol=1e-5
        ):
            raise ValueError("sina_recent_overlap_differs:" + field)
    tail = recent.loc[recent.session_date.gt(history.session_date.max()), ["session_date", *fields]]
    return pd.concat([history, tail], ignore_index=True).sort_values("session_date")
