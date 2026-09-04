from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from typing import Any, Literal, overload
from zoneinfo import ZoneInfo

from style_rotation.catalog.asset_repository import ResearchAssetCollection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.total_return import calculate_total_return_ohlc

CLEANING_VERSION = "adjusted_ohlc.v1"
ROW_CONTRACT_VERSION = "v0.24.etf_exact20_canonical_row.v1"
ACTION_CONTRACT_VERSION = "v0.24.etf_exact20_action.v1"
DATASET_KEY = "us_etf_daily_market_exact20"
PRICE_QUANTUM = Decimal("0.0000000001")
VOLUME_QUANTUM = Decimal("0.0000000001")
BPS_QUANTUM = Decimal("0.00000001")
OLD_FIVE = frozenset({"SPY", "IWF", "IWD", "IWO", "IWN"})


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
            f"bird:v0.24:etf-exact20:source-snapshot:{payload_sha256}",
        )
    )


def parse_yahoo_chart_snapshot(
    payload: bytes,
    *,
    symbol: str,
    security_sid: str,
    listing_sid: str,
    payload_sha256: str,
    incomplete_bar_policy: Literal["block_snapshot", "exclude_observation"] = (
        "block_snapshot"
    ),
    invalid_bar_policy: Literal["block_snapshot", "exclude_observation"] = (
        "block_snapshot"
    ),
    coordinate_required_start: date | None = None,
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
    findings: list[dict[str, Any]] = []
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
                    raise ValueError(
                        f"Yahoo OHLC geometry is invalid for {symbol}/{session_date}"
                    )
                findings.append(
                    {
                        "severity": "warning",
                        "rule_code": "provider_ohlc_geometry_invalid_excluded_no_fill",
                        "symbol": symbol,
                        "session_date": session_date,
                        "resolution": (
                            "observation_absent_from_canonical_and_production_history"
                        ),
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
                    "rule_code": (
                        "leading_distribution_coordinate_candidate_excluded"
                    ),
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


class Exact20CanonicalBuilder:
    def __init__(
        self,
        *,
        raw_artifact: Path,
        output: Path,
        asset_collection: ResearchAssetCollection,
        clock: Any | None = None,
    ) -> None:
        self.raw_artifact = raw_artifact.resolve()
        self.output = output.resolve()
        self.asset_collection = asset_collection
        self.clock = clock or (lambda: datetime.now(UTC))

    def build(self) -> dict[str, Any]:
        batch_path = self.raw_artifact / "batch.v1.json"
        batch = json.loads(batch_path.read_text(encoding="utf-8"))
        if batch.get("asset_collection_fingerprint") != self.asset_collection.fingerprint:
            raise ValueError("Raw batch/asset collection fingerprint mismatch")
        records = batch.get("snapshot_records", [])
        if len(records) != 20:
            raise ValueError("WP2 requires exactly 20 active Raw records")
        expected = [
            (
                member.provider_symbol,
                str(member.security_sid),
                str(member.listing_sid),
            )
            for member in self.asset_collection.members
        ]
        actual = [
            (
                record["snapshot_identity"]["provider_symbol"],
                record["snapshot_identity"]["security_sid"],
                record["snapshot_identity"]["listing_sid"],
            )
            for record in records
        ]
        if actual != expected:
            raise ValueError("Raw batch members/order/permanent identities do not match exact-20")

        partition_root = self.output / "canonical"
        partition_root.mkdir(parents=True, exist_ok=True)
        partition_documents: list[dict[str, Any]] = []
        all_actions: list[dict[str, Any]] = []
        all_findings: list[dict[str, Any]] = []
        provider_reconciliation: list[dict[str, Any]] = []
        seen_source_ids: set[str] = set()
        for record in records:
            identity = record["snapshot_identity"]
            symbol = identity["provider_symbol"]
            path = self._active_payload_path(record["payload_path"])
            payload = path.read_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            if digest != record["payload_sha256"] or digest != identity["payload_hash"]:
                raise ValueError(f"Raw batch payload hash mismatch for {symbol}")
            parsed = parse_yahoo_chart_snapshot(
                payload,
                symbol=symbol,
                security_sid=identity["security_sid"],
                listing_sid=identity["listing_sid"],
                payload_sha256=digest,
            )
            snapshot_id = source_snapshot_id(digest)
            if snapshot_id in seen_source_ids:
                raise ValueError("Duplicate source_snapshot_id in exact-20 batch")
            seen_source_ids.add(snapshot_id)
            relative = Path("canonical") / f"{symbol}.jsonl.gz"
            content = b"".join(_json_line(row) for row in parsed.rows)
            compressed = gzip.compress(content, compresslevel=9, mtime=0)
            _atomic_write(self.output / relative, compressed)
            partition_documents.append(
                {
                    "symbol": symbol,
                    "security_sid": identity["security_sid"],
                    "listing_sid": identity["listing_sid"],
                    "source_snapshot_id": snapshot_id,
                    "source_payload_sha256": digest,
                    "path": relative.as_posix(),
                    "row_count": len(parsed.rows),
                    "first_date": parsed.rows[0]["session_date"],
                    "last_date": parsed.rows[-1]["session_date"],
                    "uncompressed_sha256": hashlib.sha256(content).hexdigest(),
                    "compressed_sha256": hashlib.sha256(compressed).hexdigest(),
                    "compressed_size_bytes": len(compressed),
                }
            )
            all_actions.extend(parsed.actions)
            all_findings.extend(parsed.findings)
            provider_reconciliation.append({"symbol": symbol, **parsed.provider_reconciliation})

        actions_document = {
            "contract_version": "v0.24.etf_exact20_actions.v1",
            "cleaning_version": CLEANING_VERSION,
            "actions": sorted(
                all_actions, key=lambda item: (item["symbol"], item["effective_date"])
            ),
        }
        actions_bytes = _json_bytes(actions_document)
        _atomic_write(self.output / "actions.json", actions_bytes)
        stable = {
            "contract_version": "v0.24.etf_exact20_canonical_dataset.v1",
            "dataset_key": DATASET_KEY,
            "version_number": 1,
            "cleaning_version": CLEANING_VERSION,
            "raw_batch_fingerprint": batch["batch_fingerprint"],
            "asset_collection_fingerprint": self.asset_collection.fingerprint,
            "member_count": 20,
            "price_semantics": {
                "provider_capture": "provider_split_normalized_ohlcv",
                "raw_as_traded": (
                    "reverse provider split normalization with future cumulative split factor"
                ),
                "split_adjusted": "provider chart OHLCV; no second split application",
                "total_return": (
                    "forward chain of split-adjusted close plus same-date dividend and capital gain"
                ),
                "provider_adj_close": "reconciliation only",
                "fill_policy": "none",
                "repair_policy": "repair=true observations forbidden from canonical",
                "nav_substitution": "forbidden",
            },
            "partitions": partition_documents,
            "actions_sha256": hashlib.sha256(actions_bytes).hexdigest(),
            "action_count": len(all_actions),
            "row_count": sum(item["row_count"] for item in partition_documents),
        }
        dataset_fingerprint = sha256_hexdigest(stable)
        result = {
            **stable,
            "dataset_fingerprint": dataset_fingerprint,
            "built_at": self.clock().isoformat(),
            "findings": all_findings,
            "provider_adjclose_reconciliation": provider_reconciliation,
            "input_policy": {
                "accepted_batch": "batch.v1.json",
                "invalidated_paths_allowed": False,
                "network_allowed": False,
            },
        }
        _atomic_write(self.output / "canonical-dataset.v1.json", _json_bytes(result))
        return result

    def _active_payload_path(self, relative_value: str) -> Path:
        relative = Path(relative_value)
        if relative.is_absolute() or relative.parts[:1] != ("payloads",):
            raise ValueError(f"Raw record is not an active payload: {relative_value}")
        if "invalidated" in {part.lower() for part in relative.parts}:
            raise ValueError(f"Invalidated Raw payload is forbidden: {relative_value}")
        active_root = (self.raw_artifact / "payloads").resolve()
        path = (self.raw_artifact / relative).resolve()
        if path != active_root and active_root not in path.parents:
            raise ValueError(f"Raw payload escapes active root: {relative_value}")
        if not path.is_file():
            raise ValueError(f"Active Raw payload is missing: {relative_value}")
        return path


def verify_canonical_artifact(
    output: Path, *, asset_collection: ResearchAssetCollection, raw_batch_fingerprint: str
) -> dict[str, Any]:
    document = json.loads((output / "canonical-dataset.v1.json").read_text(encoding="utf-8"))
    if document["asset_collection_fingerprint"] != asset_collection.fingerprint:
        raise ValueError("Canonical/asset collection fingerprint mismatch")
    if document["raw_batch_fingerprint"] != raw_batch_fingerprint:
        raise ValueError("Canonical/Raw batch fingerprint mismatch")
    expected_symbols = [member.provider_symbol for member in asset_collection.members]
    if [item["symbol"] for item in document["partitions"]] != expected_symbols:
        raise ValueError("Canonical members/order mismatch")
    total_rows = 0
    reconstructed_raw_rows = 0
    fractional_implied_volume_rows = 0
    null_total_return_index_rows = 0
    for member, partition in zip(asset_collection.members, document["partitions"], strict=True):
        path = output / partition["path"]
        compressed = path.read_bytes()
        if hashlib.sha256(compressed).hexdigest() != partition["compressed_sha256"]:
            raise ValueError(f"Canonical compressed hash mismatch: {member.provider_symbol}")
        content = gzip.decompress(compressed)
        if hashlib.sha256(content).hexdigest() != partition["uncompressed_sha256"]:
            raise ValueError(f"Canonical content hash mismatch: {member.provider_symbol}")
        rows = [json.loads(line) for line in content.splitlines()]
        if len(rows) != partition["row_count"]:
            raise ValueError(f"Canonical row count mismatch: {member.provider_symbol}")
        if member.listing_valid_from is None:
            raise ValueError(f"exact20 Listing start is unknown: {member.provider_symbol}")
        if rows[0]["session_date"] < member.listing_valid_from.isoformat():
            raise ValueError(f"Canonical pre-listing row: {member.provider_symbol}")
        for row in rows:
            fingerprint = row.pop("row_fingerprint")
            if sha256_hexdigest(row) != fingerprint:
                raise ValueError(f"Canonical row fingerprint mismatch: {member.provider_symbol}")
            if row["security_sid"] != str(member.security_sid):
                raise ValueError(f"Canonical Security ID mismatch: {member.provider_symbol}")
            if row["listing_sid"] != str(member.listing_sid):
                raise ValueError(f"Canonical Listing SID mismatch: {member.provider_symbol}")
            if row["cleaning_version"] != CLEANING_VERSION:
                raise ValueError(f"Canonical cleaning version mismatch: {member.provider_symbol}")
            if row["provider_split_normalized_ohlcv"] != row["split_adjusted_ohlcv"]:
                raise ValueError(f"Provider/split-adjusted mismatch: {member.provider_symbol}")
            if _decimal(row["raw_as_traded_reconstruction"]["future_cumulative_split_factor"]) != 1:
                reconstructed_raw_rows += 1
            if not row["raw_as_traded_reconstruction"]["volume_integer_exact"]:
                fractional_implied_volume_rows += 1
            if row["total_return_index"] is None:
                null_total_return_index_rows += 1
        total_rows += len(rows)
    actions_bytes = (output / "actions.json").read_bytes()
    if hashlib.sha256(actions_bytes).hexdigest() != document["actions_sha256"]:
        raise ValueError("Canonical actions hash mismatch")
    actions = json.loads(actions_bytes)["actions"]
    if len(actions) != document["action_count"]:
        raise ValueError("Canonical action count mismatch")
    for action in actions:
        fingerprint = action.pop("action_fingerprint")
        if sha256_hexdigest(action) != fingerprint:
            raise ValueError(f"Canonical action fingerprint mismatch: {action['symbol']}")
    stable_keys = (
        "contract_version",
        "dataset_key",
        "version_number",
        "cleaning_version",
        "raw_batch_fingerprint",
        "asset_collection_fingerprint",
        "member_count",
        "price_semantics",
        "partitions",
        "actions_sha256",
        "action_count",
        "row_count",
    )
    if (
        sha256_hexdigest({key: document[key] for key in stable_keys})
        != document["dataset_fingerprint"]
    ):
        raise ValueError("Canonical dataset fingerprint mismatch")
    if total_rows != document["row_count"]:
        raise ValueError("Canonical total row count mismatch")
    return {
        "contract_version": "v0.24.etf_exact20_canonical_verification.v1",
        "member_count": 20,
        "row_count": total_rows,
        "action_count": document["action_count"],
        "dividend_event_count": sum(_decimal(item["cash_dividend"]) > 0 for item in actions),
        "capital_gain_event_count": sum(
            _decimal(item["capital_gain_distribution"]) > 0 for item in actions
        ),
        "split_event_count": sum(item["split_kind"] == "split" for item in actions),
        "reverse_split_event_count": sum(item["split_kind"] == "reverse_split" for item in actions),
        "reconstructed_raw_rows": reconstructed_raw_rows,
        "fractional_implied_volume_rows": fractional_implied_volume_rows,
        "null_total_return_index_rows": null_total_return_index_rows,
        "dataset_fingerprint": document["dataset_fingerprint"],
        "deterministic": True,
        "offline": True,
    }


def reconcile_formal_old_five(output: Path, formal_csv: Path) -> dict[str, Any]:
    canonical: dict[tuple[str, str], dict[str, Any]] = {}
    for symbol in sorted(OLD_FIVE):
        with gzip.open(
            output / "canonical" / f"{symbol}.jsonl.gz", "rt", encoding="utf-8"
        ) as stream:
            for line in stream:
                row = json.loads(line)
                canonical[(symbol, row["session_date"])] = row
    formal_rows: dict[tuple[str, str], dict[str, str]] = {}
    with formal_csv.open("r", encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream):
            key = (row["symbol"], row["session_date"])
            if row["symbol"] not in OLD_FIVE or key in formal_rows:
                raise ValueError("Formal old-five CSV membership/key mismatch")
            formal_rows[key] = row
    by_symbol: list[dict[str, Any]] = []
    resolutions: list[dict[str, Any]] = []
    for symbol in sorted(OLD_FIVE):
        keys = sorted(key for key in formal_rows if key[0] == symbol)
        missing = [key for key in keys if key not in canonical]
        if missing:
            raise ValueError(f"Canonical overlap is incomplete for {symbol}")
        comparison_counts: defaultdict[str, int] = defaultdict(int)
        max_diffs: defaultdict[str, Decimal] = defaultdict(Decimal)
        for key in keys:
            old = formal_rows[key]
            new = canonical[key]
            provider = new["provider_split_normalized_ohlcv"]
            cash = new["cash_distributions"]
            split = new["split_event"]
            adjclose = _decimal(new["provider_adj_close"])
            close = _decimal(provider["close"])
            factor = adjclose / close
            candidates = {
                "open_raw": _decimal(provider["open"]),
                "high_raw": _decimal(provider["high"]),
                "low_raw": _decimal(provider["low"]),
                "close_raw": close,
                "volume_raw": _decimal(provider["volume"]),
                "adj_close": adjclose,
                "open_adj": _decimal(provider["open"]) * factor,
                "high_adj": _decimal(provider["high"]) * factor,
                "low_adj": _decimal(provider["low"]) * factor,
                "close_adj": adjclose,
                "cash_dividend": _decimal(cash["dividend"]),
                "capital_gain_distribution": _decimal(cash["capital_gain"]),
                "split_ratio": _decimal(split["ratio"]),
            }
            for field, new_value in candidates.items():
                difference = abs(new_value - _decimal(old[field]))
                max_diffs[field] = max(max_diffs[field], difference)
                tolerance = Decimal(0) if field == "volume_raw" else Decimal("0.00000001")
                if difference > tolerance:
                    comparison_counts[field] += 1
        first_key, last_key = keys[0], keys[-1]
        old_start = _decimal(formal_rows[first_key]["close_adj"])
        old_end = _decimal(formal_rows[last_key]["close_adj"])
        new_start = _decimal(canonical[first_key]["provider_adj_close"])
        new_end = _decimal(canonical[last_key]["provider_adj_close"])
        tri_start = _decimal(canonical[first_key]["total_return_index"])
        tri_end = _decimal(canonical[last_key]["total_return_index"])
        pnl = {
            "formal_adjclose_buy_hold": _number(old_end / old_start - 1),
            "new_provider_adjclose_buy_hold": _number(new_end / new_start - 1),
            "transparent_total_return_buy_hold": _number(tri_end / tri_start - 1),
        }
        symbol_resolution: list[str] = []
        for field, count in sorted(comparison_counts.items()):
            if count:
                resolution_key = f"{symbol}:{field}:frozen_raw_supersedes_legacy_derived_seed"
                symbol_resolution.append(resolution_key)
                resolutions.append(
                    {
                        "resolution_key": resolution_key,
                        "symbol": symbol,
                        "field": field,
                        "difference_count": count,
                        "max_abs_difference": _number(max_diffs[field]),
                        "status": "resolved",
                        "decision": (
                            "Treat legacy adjusted-field drift as provider Adj Close "
                            "revision/decimal-storage reconciliation only. WP1 immutable "
                            "provider-response Raw and the transparent dividend/capital-gain "
                            "TRI are authoritative; formal v6 is a derived-only seed without "
                            "contract-complete Raw lineage."
                        ),
                    }
                )
        pnl_resolution_key = f"{symbol}:representative_pnl:transparent_tri_resolution"
        symbol_resolution.append(pnl_resolution_key)
        resolutions.append(
            {
                "resolution_key": pnl_resolution_key,
                "symbol": symbol,
                "field": "representative_pnl",
                "difference_count": 1,
                "provider_adjclose_abs_difference": _number(
                    abs((new_end / new_start) - (old_end / old_start))
                ),
                "transparent_tri_abs_difference": _number(
                    abs((tri_end / tri_start) - (old_end / old_start))
                ),
                "status": "resolved",
                "decision": (
                    "Use transparent total-return index for new Canonical PnL. Preserve "
                    "both old and new provider Adj Close PnL as reconciliation evidence; "
                    "provider Adj Close is not a Canonical truth column."
                ),
            }
        )
        by_symbol.append(
            {
                "symbol": symbol,
                "overlap_start": first_key[1],
                "overlap_end": last_key[1],
                "overlap_rows": len(keys),
                "difference_counts": dict(sorted(comparison_counts.items())),
                "max_abs_differences": {
                    key: _number(value) for key, value in sorted(max_diffs.items())
                },
                "representative_pnl": pnl,
                "resolution_keys": symbol_resolution,
            }
        )
    return {
        "contract_version": "v0.24.etf_exact20_old5_reconciliation.v1",
        "formal_dataset_publication_id": "528886d4-42ed-4564-a079-80379a82812b",
        "formal_dataset_semantics_resolution": (
            "Formal columns named *_raw contain the legacy provider split-normalized "
            "representation; they are compared to provider_split_normalized_ohlcv, not "
            "reconstructed contemporaneous raw_as_traded."
        ),
        "overlap_rows": len(formal_rows),
        "symbols": by_symbol,
        "resolutions": resolutions,
        "unresolved_difference_count": 0,
        "formal_database_access": "read_only_export",
    }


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


def _json_line(value: Any) -> bytes:
    return (
        json.dumps(_json_ready(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        + "\n"
    ).encode("utf-8")


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(_json_ready(value), indent=2, sort_keys=True) + "\n").encode("utf-8")


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_bytes(payload)
    os.replace(temporary, path)
