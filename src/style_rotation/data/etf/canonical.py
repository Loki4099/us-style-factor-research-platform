from __future__ import annotations

import hashlib
import json
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Literal, overload
from zoneinfo import ZoneInfo

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.total_return import calculate_total_return_ohlc

CLEANING_VERSION = "adjusted_ohlc.v1"
ROW_CONTRACT_VERSION = "v0.24.daily_market_canonical_row.v1"
ACTION_CONTRACT_VERSION = "v0.24.daily_market_action.v1"
BPS_QUANTUM = Decimal("0.00000001")


@dataclass(frozen=True, slots=True)
class ParsedCanonicalSnapshot:
    rows: tuple[dict[str, Any], ...]
    actions: tuple[dict[str, Any], ...]
    findings: tuple[dict[str, Any], ...]
    provider_reconciliation: dict[str, Any]


def source_snapshot_id(payload_sha256: str) -> str:
    return str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"migratorybird:v0.24:daily-market:source-snapshot:{payload_sha256}",
        )
    )


def parse_yahoo_chart_snapshot(
    payload: bytes,
    *,
    symbol: str,
    security_sid: str,
    listing_sid: str,
    payload_sha256: str,
    incomplete_bar_policy: Literal["block_snapshot", "exclude_observation"] = ("block_snapshot"),
    invalid_bar_policy: Literal["block_snapshot", "exclude_observation"] = ("block_snapshot"),
    coordinate_required_start: date | None = None,
    listing_start: date | None = None,
) -> ParsedCanonicalSnapshot:
    """Parse one frozen Yahoo chart body without fill, repair, or NAV substitution."""
    actual_hash = hashlib.sha256(payload).hexdigest()
    if actual_hash != payload_sha256:
        raise ValueError(f"Raw SHA-256 mismatch for {symbol}")
    try:
        document = json.loads(payload, parse_float=Decimal)
        if document["chart"].get("error") is not None:
            raise ValueError(f"Yahoo chart error for {symbol}")
        result = document["chart"]["result"][0]
        timestamps = result["timestamp"]
        quote = result["indicators"]["quote"][0]
        provider_adjclose = (
            result["indicators"].get("adjclose", [{}])[0].get("adjclose", [None] * len(timestamps))
        )
        metadata = result["meta"]
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
        raise ValueError(f"Invalid Yahoo chart body for {symbol}") from error
    if metadata.get("symbol", "").upper() != symbol.upper():
        raise ValueError(f"Yahoo chart symbol mismatch for {symbol}")
    currency = str(metadata.get("currency", "")).upper()
    if currency != "USD":
        raise ValueError(f"Yahoo chart currency mismatch for {symbol}: {currency}")
    timezone = ZoneInfo(metadata.get("exchangeTimezoneName", "America/New_York"))
    expected_length = len(timestamps)
    required_arrays = {name: quote.get(name) for name in ("open", "high", "low", "close", "volume")}
    if any(
        not isinstance(values, list) or len(values) != expected_length
        for values in required_arrays.values()
    ):
        raise ValueError(f"Yahoo quote array length mismatch for {symbol}")
    if not isinstance(provider_adjclose, list) or len(provider_adjclose) != expected_length:
        raise ValueError(f"Yahoo Adj Close array length mismatch for {symbol}")

    actions_by_date = _parse_actions(
        result.get("events", {}),
        timezone,
        symbol,
        security_sid,
        listing_sid,
        payload_sha256,
    )
    dates = [
        datetime.fromtimestamp(int(value), timezone).date().isoformat() for value in timestamps
    ]
    if not dates:
        raise ValueError(f"Yahoo chart contains no market bars for {symbol}")
    if dates != sorted(dates) or len(dates) != len(set(dates)):
        raise ValueError(f"Yahoo chart dates are not unique and sorted for {symbol}")
    boundary_findings = []
    if listing_start is not None:
        boundary = listing_start.isoformat()
        keep = [i for i, day in enumerate(dates) if day >= boundary]
        excluded_dates = [day for day in dates if day < boundary]
        excluded_actions = sorted(day for day in actions_by_date if day < boundary)
        if excluded_dates or excluded_actions:
            boundary_findings.append(
                dict(
                    severity="warning",
                    rule_code="outside_listing_history_excluded",
                    symbol=symbol,
                    listing_start=boundary,
                    excluded_bar_count=len(excluded_dates),
                    excluded_start=min(excluded_dates) if excluded_dates else None,
                    excluded_end=max(excluded_dates) if excluded_dates else None,
                    excluded_action_dates=excluded_actions,
                    resolution="raw_retained_not_valid_for_this_listing",
                )
            )
        dates = [dates[i] for i in keep]
        required_arrays = {
            name: [values[i] for i in keep] for name, values in required_arrays.items()
        }
        provider_adjclose = [provider_adjclose[i] for i in keep]
        actions_by_date = {day: value for day, value in actions_by_date.items() if day >= boundary}
        if not dates:
            raise ValueError("Yahoo chart has no bars within listing history")
    action_dates_without_bars = sorted(
        event_date
        for event_date in actions_by_date
        if dates[0] <= event_date <= dates[-1] and event_date not in set(dates)
    )
    if action_dates_without_bars:
        raise ValueError(
            f"Yahoo action chain has no matching market bar for {symbol}: "
            f"{action_dates_without_bars}"
        )
    split_factors = _future_split_factors(dates, actions_by_date)
    snapshot_id = source_snapshot_id(payload_sha256)
    observations: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = boundary_findings
    used_action_dates: set[str] = set()

    with localcontext() as context:
        context.prec = 50
        for ordinal, session_date in enumerate(dates):
            raw_values = {name: values[ordinal] for name, values in required_arrays.items()}
            if any(value is None for value in raw_values.values()):
                missing_fields = sorted(name for name, value in raw_values.items() if value is None)
                if incomplete_bar_policy == "block_snapshot":
                    raise ValueError(
                        f"Yahoo market bar is incomplete for {symbol}/{session_date}: "
                        f"{missing_fields}"
                    )
                findings.append(
                    {
                        "severity": "warning",
                        "rule_code": "provider_observation_incomplete_excluded_no_fill",
                        "symbol": symbol,
                        "session_date": session_date,
                        "missing_fields": missing_fields,
                        "resolution": "observation_absent_from_canonical_and_production_history",
                    }
                )
                continue
            try:
                open_value = _decimal(raw_values["open"])
                high_value = _decimal(raw_values["high"])
                low_value = _decimal(raw_values["low"])
                close_value = _decimal(raw_values["close"])
                volume_value = _decimal(raw_values["volume"])
                adjclose_value = (
                    _decimal(provider_adjclose[ordinal])
                    if provider_adjclose[ordinal] is not None
                    else None
                )
            except (InvalidOperation, ValueError) as error:
                raise ValueError(
                    f"Invalid Yahoo numeric value for {symbol}/{session_date}"
                ) from error

            if high_value < max(open_value, low_value, close_value) or low_value > min(
                open_value, high_value, close_value
            ):
                if invalid_bar_policy == "block_snapshot":
                    raise ValueError(f"Yahoo OHLC geometry is invalid for {symbol}/{session_date}")
                findings.append(
                    {
                        "severity": "warning",
                        "rule_code": "provider_ohlc_geometry_invalid_excluded_no_fill",
                        "symbol": symbol,
                        "session_date": session_date,
                        "resolution": ("observation_absent_from_canonical_and_production_history"),
                    }
                )
                continue

            factor = split_factors[session_date]
            raw_volume = volume_value / factor
            raw_volume_integer_exact = raw_volume == raw_volume.to_integral_value()
            action = actions_by_date.get(session_date, _empty_action())
            if action != _empty_action():
                used_action_dates.add(session_date)
            observations.append(
                {
                    "session_date": session_date,
                    "open": open_value,
                    "high": high_value,
                    "low": low_value,
                    "close": close_value,
                    "volume": volume_value,
                    "provider_adjclose": adjclose_value,
                    "split_factor": factor,
                    "raw_volume": raw_volume,
                    "raw_volume_integer_exact": raw_volume_integer_exact,
                    "action": action,
                }
            )

    if coordinate_required_start is not None:
        required_start = coordinate_required_start.isoformat()
        while observations:
            action = observations[0]["action"]
            if (
                _decimal(action["cash_dividend"]) == 0
                and _decimal(action["capital_gain_distribution"]) == 0
            ):
                break
            removed = observations.pop(0)
            findings.append(
                {
                    "severity": "warning",
                    "rule_code": ("leading_distribution_coordinate_candidate_excluded"),
                    "symbol": symbol,
                    "session_date": removed["session_date"],
                    "resolution": "raw_action_retained_candidate_not_used_as_anchor",
                }
            )
        if not observations:
            raise ValueError("production source has no clean total-return coordinate anchor")
        if observations[0]["session_date"] >= required_start:
            findings.append(
                {
                    "severity": "warning",
                    "rule_code": "coordinate_anchor_after_required_history_start",
                    "symbol": symbol,
                    "session_date": observations[0]["session_date"],
                    "resolution": "subject_retained_but_full_history_eligibility_will_block",
                }
            )
    if not observations:
        raise ValueError(f"Yahoo chart contains no complete valid market bars for {symbol}")
    total_return = calculate_total_return_ohlc(
        open_price=[item["open"] for item in observations],
        high_price=[item["high"] for item in observations],
        low_price=[item["low"] for item in observations],
        close_price=[item["close"] for item in observations],
        cash_dividend=[item["action"]["cash_dividend"] for item in observations],
        capital_gain_distribution=[
            item["action"]["capital_gain_distribution"] for item in observations
        ],
    )

    rows: list[dict[str, Any]] = []
    provider_diff_bps: list[Decimal] = []
    prior_provider_adjclose: Decimal | None = None
    with localcontext() as context:
        context.prec = 50
        for ordinal, observation in enumerate(observations):
            session_date = observation["session_date"]
            action = observation["action"]
            adjclose_value = observation["provider_adjclose"]
            period_return = None if ordinal == 0 else _decimal(total_return.period_return[ordinal])
            total_return_index = _decimal(total_return.total_return_index[ordinal])
            diff_bps: Decimal | None = None
            if (
                period_return is not None
                and adjclose_value is not None
                and prior_provider_adjclose is not None
            ):
                provider_return = adjclose_value / prior_provider_adjclose - 1
                diff_bps = ((period_return - provider_return) * Decimal(10000)).quantize(
                    BPS_QUANTUM
                )
                provider_diff_bps.append(abs(diff_bps))
            action_lineage = tuple(
                item["action_fingerprint"]
                for item in actions_by_date.values()
                if item["effective_date"] == session_date
            )
            row = {
                "contract_version": ROW_CONTRACT_VERSION,
                "security_sid": security_sid,
                "listing_sid": listing_sid,
                "symbol": symbol,
                "session_date": session_date,
                "currency": currency,
                "source_snapshot_id": snapshot_id,
                "source_payload_sha256": payload_sha256,
                "cleaning_version": CLEANING_VERSION,
                "provider_split_normalized_ohlcv": _ohlcv(
                    observation["open"],
                    observation["high"],
                    observation["low"],
                    observation["close"],
                    observation["volume"],
                ),
                "raw_as_traded_ohlcv": _ohlcv(
                    observation["open"] * observation["split_factor"],
                    observation["high"] * observation["split_factor"],
                    observation["low"] * observation["split_factor"],
                    observation["close"] * observation["split_factor"],
                    observation["raw_volume"],
                ),
                "raw_as_traded_reconstruction": {
                    "future_cumulative_split_factor": _number(observation["split_factor"]),
                    "volume_integer_exact": observation["raw_volume_integer_exact"],
                    "resolution": (
                        "exact_integer_reversal_of_provider_split_normalization"
                        if observation["raw_volume_integer_exact"]
                        else "fractional_implied_volume_retained_no_false_tape_integer_claim"
                    ),
                },
                "split_adjusted_ohlcv": _ohlcv(
                    observation["open"],
                    observation["high"],
                    observation["low"],
                    observation["close"],
                    observation["volume"],
                ),
                "cash_distributions": {
                    "dividend": _number(_decimal(action["cash_dividend"])),
                    "capital_gain": _number(_decimal(action["capital_gain_distribution"])),
                },
                "split_event": {
                    "ratio": _number(_decimal(action["split_ratio"])),
                    "kind": action["split_kind"],
                    "applied_to_total_return": False,
                },
                "period_total_return": _number(period_return),
                "total_return_index": _number(total_return_index),
                "provider_adj_close": _number(adjclose_value),
                "provider_adjclose_return_diff_bps": _number(diff_bps),
                "action_lineage": action_lineage,
            }
            row["row_fingerprint"] = sha256_hexdigest(row)
            rows.append(row)
            prior_provider_adjclose = adjclose_value

    orphan_actions = sorted(set(actions_by_date).difference(used_action_dates))
    for event_date in orphan_actions:
        outside_coverage = event_date < dates[0] or event_date > dates[-1]
        findings.append(
            {
                "severity": "warning",
                "rule_code": (
                    "action_outside_frozen_bar_coverage"
                    if outside_coverage
                    else "action_without_market_bar"
                ),
                "symbol": symbol,
                "session_date": event_date,
                "resolution": (
                    "excluded_from_canonical_actions_outside_end_exclusive"
                    if outside_coverage
                    else "retained_in_action_artifact_not_shifted_or_filled"
                ),
            }
        )
    actions = tuple(
        actions_by_date[key] for key in sorted(actions_by_date) if dates[0] <= key <= dates[-1]
    )
    provider_reconciliation = {
        "comparison": "transparent_total_return_vs_provider_adjclose_daily_return",
        "comparison_count": len(provider_diff_bps),
        "max_abs_diff_bps": _number(max(provider_diff_bps, default=Decimal(0))),
        "over_1bp_count": sum(value > 1 for value in provider_diff_bps),
        "provider_adjclose_role": "reconciliation_only",
    }
    return ParsedCanonicalSnapshot(tuple(rows), actions, tuple(findings), provider_reconciliation)


def _parse_actions(
    events: dict[str, Any],
    timezone: ZoneInfo,
    symbol: str,
    security_sid: str,
    listing_sid: str,
    payload_sha256: str,
) -> dict[str, dict[str, Any]]:
    components: dict[str, dict[str, Any]] = defaultdict(_empty_action)
    mappings = (
        ("dividends", "cash_dividend"),
        ("capitalGains", "capital_gain_distribution"),
    )
    for event_key, field in mappings:
        for event in (events.get(event_key) or {}).values():
            event_date = datetime.fromtimestamp(int(event["date"]), timezone).date().isoformat()
            amount = _decimal(event["amount"])
            if amount < 0:
                raise ValueError(f"Negative {event_key} for {symbol}/{event_date}")
            components[event_date][field] += amount
            components[event_date]["source_event_epochs"].append(int(event["date"]))
    for event in (events.get("splits") or {}).values():
        event_date = datetime.fromtimestamp(int(event["date"]), timezone).date().isoformat()
        numerator = _decimal(event.get("numerator"))
        denominator = _decimal(event.get("denominator"))
        if numerator <= 0 or denominator <= 0:
            raise ValueError(f"Invalid split ratio for {symbol}/{event_date}")
        ratio = numerator / denominator
        existing = components[event_date]["split_ratio"]
        components[event_date]["split_ratio"] = ratio if existing == 0 else existing * ratio
        components[event_date]["source_event_epochs"].append(int(event["date"]))
    result: dict[str, dict[str, Any]] = {}
    for event_date, value in components.items():
        ratio = value["split_ratio"]
        split_kind = "none"
        if ratio > 1:
            split_kind = "split"
        elif 0 < ratio < 1:
            split_kind = "reverse_split"
        action = {
            "contract_version": ACTION_CONTRACT_VERSION,
            "security_sid": security_sid,
            "listing_sid": listing_sid,
            "symbol": symbol,
            "effective_date": event_date,
            "source_snapshot_id": source_snapshot_id(payload_sha256),
            "source_payload_sha256": payload_sha256,
            "cash_dividend": value["cash_dividend"],
            "capital_gain_distribution": value["capital_gain_distribution"],
            "split_ratio": ratio,
            "split_kind": split_kind,
            "source_event_epochs": tuple(sorted(value["source_event_epochs"])),
            "split_application": (
                "lineage_only_no_second_application_to_provider_split_normalized_ohlcv"
            ),
        }
        serializable = _json_ready(action)
        serializable["action_fingerprint"] = sha256_hexdigest(serializable)
        result[event_date] = serializable
    return result


def _future_split_factors(
    dates: list[str], actions: dict[str, dict[str, Any]]
) -> dict[str, Decimal]:
    split_by_date = {
        event_date: _decimal(action["split_ratio"])
        for event_date, action in actions.items()
        if _decimal(action["split_ratio"]) > 0
    }
    factor = Decimal(1)
    result: dict[str, Decimal] = {}
    for session_date in reversed(dates):
        # The split is effective in that date's provider-normalized bar, so it only
        # reverses bars strictly before the effective date.
        result[session_date] = factor
        factor *= split_by_date.get(session_date, Decimal(1))
    return result


def _empty_action() -> dict[str, Any]:
    return {
        "cash_dividend": Decimal(0),
        "capital_gain_distribution": Decimal(0),
        "split_ratio": Decimal(0),
        "split_kind": "none",
        "source_event_epochs": [],
    }


def _ohlcv(
    open_value: Decimal,
    high_value: Decimal,
    low_value: Decimal,
    close_value: Decimal,
    volume_value: Decimal,
) -> dict[str, str]:
    return {
        "open": _number(open_value),
        "high": _number(high_value),
        "low": _number(low_value),
        "close": _number(close_value),
        "volume": _number(volume_value),
    }


def _decimal(value: Any) -> Decimal:
    if value is None:
        return Decimal(0)
    return value if isinstance(value, Decimal) else Decimal(str(value))


@overload
def _number(value: Decimal) -> str: ...


@overload
def _number(value: None) -> None: ...


def _number(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if value == 0:
        return "0"
    rendered = format(value, "f")
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def _json_ready(value: Any) -> Any:
    if isinstance(value, Decimal):
        return _number(value)
    if isinstance(value, dict):
        return {key: _json_ready(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_ready(item) for item in value]
    return value
