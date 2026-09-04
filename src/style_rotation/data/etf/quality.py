from __future__ import annotations

import csv
import gzip
import json
import os
from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from style_rotation.catalog.asset_repository import ResearchAssetCollection
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.calendar import XNYSCalendarGenerator
from style_rotation.data.etf.canonical import CLEANING_VERSION, verify_canonical_artifact

CANONICAL_FINGERPRINT = "94b9395ebe4d683df2830d4c88341b7954196ca585e06ca7922515bd7aa74d90"
QUALITY_KEY = "us_etf_exact20_quality"
QUALITY_VERSION = 1
RULESET_VERSION = "v0.24.etf_exact20_quality_rules.v1"
CALENDAR_CONTRACT = "v0.24.etf_exact20_xnys_calendar.v1"
PROVIDER_ADJ_REVIEW_BPS = Decimal("1")
PROVIDER_ADJ_HARD_BPS = Decimal("25")
EXTREME_RETURN = Decimal("0.50")
WARMUP_START = date(2004, 12, 31)
EVALUATION_END = date(2026, 6, 30)


class Exact20QualityBuilder:
    def __init__(
        self,
        *,
        canonical_artifact: Path,
        asset_collection: ResearchAssetCollection,
        formal_calendar_csv: Path,
        output: Path,
        clock: Any | None = None,
    ) -> None:
        self.canonical_artifact = canonical_artifact.resolve()
        self.asset_collection = asset_collection
        self._listing_starts = tuple(
            item.listing_valid_from
            for item in asset_collection.members
            if item.listing_valid_from is not None
        )
        if len(self._listing_starts) != len(asset_collection.members):
            raise ValueError("exact20 Listings require known start dates")
        self.formal_calendar_csv = formal_calendar_csv.resolve()
        self.output = output.resolve()
        self.clock = clock or (lambda: datetime.now(UTC))

    def build(self) -> dict[str, Any]:
        canonical = json.loads(
            (self.canonical_artifact / "canonical-dataset.v1.json").read_text(encoding="utf-8")
        )
        if canonical.get("dataset_fingerprint") != CANONICAL_FINGERPRINT:
            raise ValueError("WP3 input Canonical fingerprint is not the frozen WP2 Gate")
        verification = verify_canonical_artifact(
            self.canonical_artifact,
            asset_collection=self.asset_collection,
            raw_batch_fingerprint=canonical["raw_batch_fingerprint"],
        )
        if verification["dataset_fingerprint"] != CANONICAL_FINGERPRINT:
            raise ValueError("Canonical offline verification did not reproduce frozen fingerprint")
        calendar = self._calendar_document()
        _atomic_write(self.output / "xnys-calendar.v1.json", _json_bytes(calendar))
        sessions = frozenset(calendar["sessions"])
        actions_document = json.loads(
            (self.canonical_artifact / "actions.json").read_text(encoding="utf-8")
        )
        actions_by_symbol: dict[str, list[dict[str, Any]]] = defaultdict(list)
        action_fingerprints: dict[tuple[str, str], set[str]] = defaultdict(set)
        findings: list[dict[str, Any]] = []
        for action in actions_document["actions"]:
            actions_by_symbol[action["symbol"]].append(action)
            action_fingerprints[(action["symbol"], action["effective_date"])].add(
                action["action_fingerprint"]
            )
        summaries: list[dict[str, Any]] = []
        allowed_subtypes = {"broad_market", "style", "sector", "treasury"}
        special_tokens = ("LEVERAGED", "INVERSE", "-1X", "-2X", "-3X", " ETN")

        for member, partition in zip(
            self.asset_collection.members,
            canonical["partitions"],
            strict=True,
        ):
            symbol = member.provider_symbol
            rows = _read_partition(self.canonical_artifact / partition["path"])
            symbol_findings: list[dict[str, Any]] = []
            seen_dates: set[str] = set()
            zero_dates: list[str] = []
            raw_jump_dates: list[str] = []
            extreme_split_dates: list[str] = []
            extreme_tri_dates: list[str] = []
            adj_review_dates: list[str] = []
            max_abs_split_return = Decimal(0)
            max_abs_tri_return = Decimal(0)
            max_abs_adj_bps = Decimal(0)
            prior_split_close: Decimal | None = None
            prior_raw_close: Decimal | None = None

            if member.research_role not in allowed_subtypes or any(
                token in member.name.upper() for token in special_tokens
            ):
                symbol_findings.append(
                    _finding(
                        "error",
                        "special_etp_subtype_mixed_into_exact20",
                        symbol=symbol,
                        details={"subtype": member.research_role, "name": member.name},
                    )
                )
            if member.venue_mic not in {"ARCX", "XNAS"} or member.currency != "USD":
                symbol_findings.append(
                    _finding(
                        "error",
                        "manifest_identity_mismatch",
                        symbol=symbol,
                        details={
                            "venue_mic": member.venue_mic,
                            "currency": member.currency,
                        },
                    )
                )

            for row in rows:
                session_date = row.get("session_date")
                if not isinstance(session_date, str):
                    symbol_findings.append(
                        _finding(
                            "error",
                            "invalid_session_date",
                            symbol=symbol,
                            details={"session_date": session_date},
                        )
                    )
                    continue
                if session_date in seen_dates:
                    symbol_findings.append(
                        _finding("error", "duplicate_date", symbol=symbol, event_date=session_date)
                    )
                seen_dates.add(session_date)
                if session_date not in sessions:
                    symbol_findings.append(
                        _finding(
                            "error", "non_xnys_session", symbol=symbol, event_date=session_date
                        )
                    )
                if member.listing_valid_from is None:
                    raise ValueError(f"exact20 Listing start is unknown: {member.provider_symbol}")
                if session_date < member.listing_valid_from.isoformat():
                    symbol_findings.append(
                        _finding(
                            "error",
                            "prelisting_observation",
                            symbol=symbol,
                            event_date=session_date,
                        )
                    )
                required = {
                    "security_sid": row.get("security_sid"),
                    "currency": row.get("currency"),
                    "source_snapshot_id": row.get("source_snapshot_id"),
                    "source_payload_sha256": row.get("source_payload_sha256"),
                    "cleaning_version": row.get("cleaning_version"),
                    "total_return_index": row.get("total_return_index"),
                    "raw_as_traded_ohlcv": row.get("raw_as_traded_ohlcv"),
                    "split_adjusted_ohlcv": row.get("split_adjusted_ohlcv"),
                    "row_fingerprint": row.get("row_fingerprint"),
                }
                null_fields = sorted(key for key, value in required.items() if value is None)
                if null_fields:
                    symbol_findings.append(
                        _finding(
                            "error",
                            "required_field_null",
                            symbol=symbol,
                            event_date=session_date,
                            details={"fields": null_fields},
                        )
                    )
                    continue
                identity_errors: dict[str, Any] = {}
                if row["symbol"] != symbol:
                    identity_errors["symbol"] = row["symbol"]
                if row["security_sid"] != str(member.security_sid):
                    identity_errors["security_sid"] = row["security_sid"]
                if row["currency"] != member.currency:
                    identity_errors["currency"] = row["currency"]
                if row["cleaning_version"] != CLEANING_VERSION:
                    identity_errors["cleaning_version"] = row["cleaning_version"]
                if row["source_snapshot_id"] != partition["source_snapshot_id"]:
                    identity_errors["source_snapshot_id"] = row["source_snapshot_id"]
                if row["source_payload_sha256"] != partition["source_payload_sha256"]:
                    identity_errors["source_payload_sha256"] = row["source_payload_sha256"]
                if identity_errors:
                    symbol_findings.append(
                        _finding(
                            "error",
                            "identity_or_lineage_mismatch",
                            symbol=symbol,
                            event_date=session_date,
                            details=identity_errors,
                        )
                    )

                raw_values = row["raw_as_traded_ohlcv"]
                split_values = row["split_adjusted_ohlcv"]
                for semantics, values in (
                    ("raw_as_traded", raw_values),
                    ("split_adjusted", split_values),
                ):
                    prices = [_decimal(values[key]) for key in ("open", "high", "low", "close")]
                    volume = _decimal(values["volume"])
                    if any(value <= 0 for value in prices):
                        symbol_findings.append(
                            _finding(
                                "error",
                                "nonpositive_ohlc",
                                symbol=symbol,
                                event_date=session_date,
                                details={"semantics": semantics},
                            )
                        )
                    if prices[1] < max(prices[0], prices[3]) or prices[2] > min(
                        prices[0], prices[3]
                    ):
                        symbol_findings.append(
                            _finding(
                                "error",
                                "ohlc_envelope_error",
                                symbol=symbol,
                                event_date=session_date,
                                details={"semantics": semantics},
                            )
                        )
                    if volume < 0:
                        symbol_findings.append(
                            _finding(
                                "error",
                                "negative_volume",
                                symbol=symbol,
                                event_date=session_date,
                                details={"semantics": semantics},
                            )
                        )
                split_volume = _decimal(split_values["volume"])
                if split_volume == 0:
                    zero_dates.append(session_date)
                    symbol_findings.append(
                        _finding(
                            "review",
                            "zero_volume",
                            symbol=symbol,
                            event_date=session_date,
                            resolution=_resolution(
                                "resolved",
                                "session_only_zero_volume",
                                "Mark only this session invalid and reset the "
                                "consecutive-504-session streak; never permanently exclude "
                                "the ETF.",
                            ),
                        )
                    )

                raw_close = _decimal(raw_values["close"])
                split_close = _decimal(split_values["close"])
                if prior_split_close is not None and prior_raw_close is not None:
                    raw_ratio = raw_close / prior_raw_close
                    if _near_ten_or_hundred(raw_ratio):
                        raw_jump_dates.append(session_date)
                        split_ratio = _decimal(row["split_event"]["ratio"])
                        explained = split_ratio > 0
                        symbol_findings.append(
                            _finding(
                                "review",
                                "raw_price_10x_100x_jump",
                                symbol=symbol,
                                event_date=session_date,
                                details={"raw_close_ratio": _number(raw_ratio)},
                                resolution=(
                                    _resolution(
                                        "resolved",
                                        "corporate_action_unit_change",
                                        "Contemporaneous raw-price jump is linked to the "
                                        "frozen split action; split-adjusted return is the "
                                        "research return.",
                                    )
                                    if explained
                                    else None
                                ),
                            )
                        )
                    split_return = split_close / prior_split_close - 1
                    max_abs_split_return = max(max_abs_split_return, abs(split_return))
                    if abs(split_return) > EXTREME_RETURN:
                        extreme_split_dates.append(session_date)
                        symbol_findings.append(
                            _finding(
                                "review",
                                "extreme_split_adjusted_return",
                                symbol=symbol,
                                event_date=session_date,
                                details={"return": _number(split_return)},
                                resolution=_extreme_return_resolution(row),
                            )
                        )
                prior_split_close = split_close
                prior_raw_close = raw_close
                period_return = row.get("period_total_return")
                if period_return is not None:
                    tri_return = _decimal(period_return)
                    max_abs_tri_return = max(max_abs_tri_return, abs(tri_return))
                    if abs(tri_return) > EXTREME_RETURN:
                        extreme_tri_dates.append(session_date)
                        symbol_findings.append(
                            _finding(
                                "review",
                                "extreme_total_return",
                                symbol=symbol,
                                event_date=session_date,
                                details={"return": _number(tri_return)},
                                resolution=_extreme_return_resolution(row),
                            )
                        )
                adj_diff = row.get("provider_adjclose_return_diff_bps")
                if adj_diff is not None:
                    abs_diff = abs(_decimal(adj_diff))
                    max_abs_adj_bps = max(max_abs_adj_bps, abs_diff)
                    if abs_diff > PROVIDER_ADJ_HARD_BPS:
                        symbol_findings.append(
                            _finding(
                                "error",
                                "severe_provider_adjclose_mismatch",
                                symbol=symbol,
                                event_date=session_date,
                                details={"abs_diff_bps": _number(abs_diff)},
                            )
                        )
                    elif abs_diff > PROVIDER_ADJ_REVIEW_BPS:
                        adj_review_dates.append(session_date)
                        symbol_findings.append(
                            _finding(
                                "review",
                                "provider_adjclose_difference",
                                symbol=symbol,
                                event_date=session_date,
                                details={"abs_diff_bps": _number(abs_diff)},
                                resolution=_resolution(
                                    "resolved",
                                    "transparent_tri_authoritative",
                                    "Provider Adj Close remains reconciliation-only; frozen "
                                    "split-normalized close and explicit cash distributions "
                                    "define Canonical TRI.",
                                ),
                            )
                        )
                expected_lineage = action_fingerprints.get((symbol, session_date), set())
                if set(row["action_lineage"]) != expected_lineage:
                    symbol_findings.append(
                        _finding(
                            "error",
                            "action_lineage_mismatch",
                            symbol=symbol,
                            event_date=session_date,
                        )
                    )

            first_date, last_date = rows[0]["session_date"], rows[-1]["session_date"]
            expected = {
                item
                for item in sessions
                if max(first_date, WARMUP_START.isoformat()) <= item <= last_date
            }
            missing_dates = sorted(expected.difference(seen_dates))
            for missing_date in missing_dates:
                symbol_findings.append(
                    _finding(
                        "error",
                        "critical_missing_bar",
                        symbol=symbol,
                        event_date=missing_date,
                        details={"eligibility_effect": "session_invalid_and_504_streak_reset_only"},
                    )
                )
            actions = actions_by_symbol[symbol]
            action_keys = [item["effective_date"] for item in actions]
            if len(action_keys) != len(set(action_keys)):
                symbol_findings.append(
                    _finding("error", "conflicting_corporate_actions", symbol=symbol)
                )
            for action in actions:
                dividend = _decimal(action["cash_dividend"])
                gain = _decimal(action["capital_gain_distribution"])
                split_ratio = _decimal(action["split_ratio"])
                invalid_split = split_ratio < 0 or (
                    action["split_kind"] != "none" and split_ratio <= 0
                )
                if dividend < 0 or gain < 0 or invalid_split:
                    symbol_findings.append(
                        _finding(
                            "error",
                            "illegal_corporate_action_value",
                            symbol=symbol,
                            event_date=action["effective_date"],
                        )
                    )
            findings.extend(symbol_findings)
            summaries.append(
                {
                    "symbol": symbol,
                    "security_sid": str(member.security_sid),
                    "subtype": member.research_role,
                    "coverage_start": first_date,
                    "coverage_end": last_date,
                    "observation_count": len(rows),
                    "critical_expected_session_count": len(expected),
                    "critical_missing_count": len(missing_dates),
                    "critical_missing_dates": missing_dates,
                    "zero_volume_count": len(zero_dates),
                    "zero_volume_dates": zero_dates,
                    "actions": {
                        "dividends": sum(_decimal(item["cash_dividend"]) > 0 for item in actions),
                        "capital_gains": sum(
                            _decimal(item["capital_gain_distribution"]) > 0 for item in actions
                        ),
                        "splits": sum(item["split_kind"] == "split" for item in actions),
                        "reverse_splits": sum(
                            item["split_kind"] == "reverse_split" for item in actions
                        ),
                    },
                    "anomalies": {
                        "raw_10x_100x_jump_count": len(raw_jump_dates),
                        "extreme_split_adjusted_return_count": len(extreme_split_dates),
                        "extreme_total_return_count": len(extreme_tri_dates),
                        "provider_adjclose_review_count": len(adj_review_dates),
                    },
                    "max_abs_split_adjusted_return": _number(max_abs_split_return),
                    "max_abs_total_return": _number(max_abs_tri_return),
                    "max_abs_provider_adjclose_diff_bps": _number(max_abs_adj_bps),
                    "eligibility_policy": (
                        "missing_or_zero_affects_only_that_session_and_resets_"
                        "consecutive_504_streak"
                    ),
                }
            )

        findings.extend(self._dataset_reviews())
        findings = sorted(
            findings,
            key=lambda item: (
                item["severity"],
                item["rule_code"],
                item.get("symbol") or "",
                item.get("event_date") or "",
                item["finding_id"],
            ),
        )
        version_diff = self._version_diff(canonical)
        _atomic_write(self.output / "version-diff.v1.json", _json_bytes(version_diff))
        error_count = sum(item["severity"] == "error" for item in findings)
        review_count = sum(item["severity"] == "review" for item in findings)
        unresolved_reviews = sum(
            item["severity"] == "review" and item.get("resolution") is None for item in findings
        )
        stable = {
            "contract_version": "v0.24.etf_exact20_quality.v1",
            "quality_key": QUALITY_KEY,
            "version_number": QUALITY_VERSION,
            "ruleset_version": RULESET_VERSION,
            "canonical_fingerprint": CANONICAL_FINGERPRINT,
            "asset_collection_fingerprint": self.asset_collection.fingerprint,
            "calendar_fingerprint": calendar["calendar_fingerprint"],
            "member_count": 20,
            "summaries": summaries,
            "findings": findings,
            "version_diff_fingerprint": version_diff["version_diff_fingerprint"],
            "thresholds": {
                "provider_adj_review_bps": _number(PROVIDER_ADJ_REVIEW_BPS),
                "provider_adj_hard_bps": _number(PROVIDER_ADJ_HARD_BPS),
                "extreme_absolute_return": _number(EXTREME_RETURN),
            },
        }
        quality_fingerprint = sha256_hexdigest(stable)
        gate_status = "passed" if error_count == 0 and unresolved_reviews == 0 else "failed"
        report = {
            **stable,
            "quality_fingerprint": quality_fingerprint,
            "built_at": self.clock().isoformat(),
            "error_count": error_count,
            "review_count": review_count,
            "resolved_review_count": review_count - unresolved_reviews,
            "unresolved_review_count": unresolved_reviews,
            "gate_status": gate_status,
            "formal_database_access": "read_only_calendar_export_only",
            "network_access_during_quality": False,
        }
        _atomic_write(self.output / "quality.v1.json", _json_bytes(report))
        return report

    def _calendar_document(self) -> dict[str, Any]:
        start = min(self._listing_starts)
        end = EVALUATION_END
        generated = XNYSCalendarGenerator().generate(start, end)
        sessions = [item.session_date.isoformat() for item in generated.sessions]
        with self.formal_calendar_csv.open("r", encoding="utf-8", newline="") as stream:
            formal = [row["session_date"] for row in csv.DictReader(stream)]
        overlap = [
            item
            for item in sessions
            if WARMUP_START.isoformat() <= item <= EVALUATION_END.isoformat()
        ]
        if overlap != formal:
            raise ValueError("Generated XNYS Calendar is not exact-parity with formal v5")
        stable = {
            "contract_version": CALENDAR_CONTRACT,
            "calendar_key": "XNYS",
            "library_name": generated.library_name,
            "library_version": generated.library_version,
            "coverage_start": start.isoformat(),
            "coverage_end": end.isoformat(),
            "session_count": len(sessions),
            "sessions": sessions,
            "formal_v5_parity": {
                "calendar_version_id": "71662bd1-3204-46ee-a5d5-f603ad0c09b0",
                "semantic_fingerprint": (
                    "b9f648b25e6fbc30f219eb25e4182766042599fcec30c39fc3c8be480d8893a1"
                ),
                "coverage_start": WARMUP_START.isoformat(),
                "coverage_end": EVALUATION_END.isoformat(),
                "session_count": len(formal),
                "exact": True,
            },
        }
        return {**stable, "calendar_fingerprint": sha256_hexdigest(stable)}

    def _dataset_reviews(self) -> list[dict[str, Any]]:
        return [
            _finding(
                "review",
                "repair_true_false_difference",
                details={"alternate_observation_count": 0},
                resolution=_resolution(
                    "not_run",
                    "no_repair_alternate_observation",
                    "No repair=True Alternate Observation exists. Comparison was not run "
                    "and no parity claim is made; repair data cannot enter Canonical "
                    "automatically.",
                ),
            ),
            _finding(
                "review",
                "independent_action_source_difference",
                details={"independent_action_artifact_count": 0},
                resolution=_resolution(
                    "not_run",
                    "no_entitled_independent_action_artifact",
                    "No independently entitled action-history artifact is in the frozen input "
                    "closure. Comparison was not run; Yahoo Raw action lineage remains "
                    "disclosed as research-only.",
                ),
            ),
        ]

    def _version_diff(self, canonical: dict[str, Any]) -> dict[str, Any]:
        old_symbols = ["IWD", "IWF", "IWN", "IWO", "SPY"]
        new_symbols = [member.provider_symbol for member in self.asset_collection.members]
        stable = {
            "contract_version": "v0.24.etf_exact20_dataset_version_diff.v1",
            "predecessor": {
                "dataset_publication_id": "528886d4-42ed-4564-a079-80379a82812b",
                "dataset_key": "us_etf_daily_market_canonical",
                "version_number": 6,
                "fingerprint": "c0e1c7590bf95e7476094aad51f7110c48d01189ca354fc13ab6c7422a2fb44d",
                "row_count": 27035,
                "members": old_symbols,
                "lineage_status": "derived_only_legacy_seed",
            },
            "successor": {
                "dataset_key": canonical["dataset_key"],
                "version_number": canonical["version_number"],
                "fingerprint": canonical["dataset_fingerprint"],
                "row_count": canonical["row_count"],
                "members": new_symbols,
            },
            "added_members": [item for item in new_symbols if item not in old_symbols],
            "removed_members": [],
            "row_count_change": canonical["row_count"] - 27035,
            "semantic_changes": [
                "exact20 permanent Security identities",
                "provider_split_normalized separated from reconstructed raw_as_traded",
                "explicit split_adjusted OHLCV",
                "transparent dividend/capital-gain total_return_index",
                "row/source/action lineage fingerprints",
            ],
            "old5_reconciliation": {
                "overlap_rows": 27035,
                "resolution_count": 30,
                "unresolved_difference_count": 0,
                "path": "../etf_exact20_canonical_wp2/old5-reconciliation.v1.json",
            },
        }
        return {**stable, "version_diff_fingerprint": sha256_hexdigest(stable)}


def verify_quality_artifact(output: Path) -> dict[str, Any]:
    report = json.loads((output / "quality.v1.json").read_text(encoding="utf-8"))
    calendar = json.loads((output / "xnys-calendar.v1.json").read_text(encoding="utf-8"))
    version_diff = json.loads((output / "version-diff.v1.json").read_text(encoding="utf-8"))
    if report["canonical_fingerprint"] != CANONICAL_FINGERPRINT:
        raise ValueError("Quality Canonical fingerprint mismatch")
    calendar_stable = {
        key: value for key, value in calendar.items() if key != "calendar_fingerprint"
    }
    if sha256_hexdigest(calendar_stable) != calendar["calendar_fingerprint"]:
        raise ValueError("Quality Calendar fingerprint mismatch")
    version_stable = {
        key: value for key, value in version_diff.items() if key != "version_diff_fingerprint"
    }
    if sha256_hexdigest(version_stable) != version_diff["version_diff_fingerprint"]:
        raise ValueError("Quality version-diff fingerprint mismatch")
    stable_keys = (
        "contract_version",
        "quality_key",
        "version_number",
        "ruleset_version",
        "canonical_fingerprint",
        "asset_collection_fingerprint",
        "calendar_fingerprint",
        "member_count",
        "summaries",
        "findings",
        "version_diff_fingerprint",
        "thresholds",
    )
    if sha256_hexdigest({key: report[key] for key in stable_keys}) != report["quality_fingerprint"]:
        raise ValueError("Quality fingerprint mismatch")
    expected_errors = sum(item["severity"] == "error" for item in report["findings"])
    expected_reviews = sum(item["severity"] == "review" for item in report["findings"])
    unresolved = sum(
        item["severity"] == "review" and item.get("resolution") is None
        for item in report["findings"]
    )
    if (expected_errors, expected_reviews, unresolved) != (
        report["error_count"],
        report["review_count"],
        report["unresolved_review_count"],
    ):
        raise ValueError("Quality finding totals mismatch")
    expected_gate = "passed" if expected_errors == 0 and unresolved == 0 else "failed"
    if report["gate_status"] != expected_gate:
        raise ValueError("Quality Gate status mismatch")
    return {
        "contract_version": "v0.24.etf_exact20_quality_verification.v1",
        "quality_fingerprint": report["quality_fingerprint"],
        "error_count": expected_errors,
        "review_count": expected_reviews,
        "unresolved_review_count": unresolved,
        "gate_status": expected_gate,
        "member_count": report["member_count"],
        "offline": True,
    }


def _read_partition(path: Path) -> list[dict[str, Any]]:
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]


def _near_ten_or_hundred(ratio: Decimal) -> bool:
    if ratio <= 0:
        return False
    magnitude = ratio if ratio >= 1 else 1 / ratio
    return Decimal("8.5") <= magnitude <= Decimal("11.5") or Decimal("85") <= magnitude <= Decimal(
        "115"
    )


def _extreme_return_resolution(row: dict[str, Any]) -> dict[str, Any] | None:
    diff = row.get("provider_adjclose_return_diff_bps")
    if diff is None or abs(_decimal(diff)) > PROVIDER_ADJ_HARD_BPS:
        return None
    return _resolution(
        "resolved",
        "provider_reconciliation_and_action_lineage_corroborated",
        "Frozen provider Adj Close reconciliation is within the hard tolerance and explicit "
        "action lineage is retained; keep the observation for WP3 review disclosure.",
    )


def _finding(
    severity: str,
    rule_code: str,
    *,
    symbol: str | None = None,
    event_date: str | None = None,
    details: dict[str, Any] | None = None,
    resolution: dict[str, Any] | None = None,
) -> dict[str, Any]:
    identity = {
        "severity": severity,
        "rule_code": rule_code,
        "symbol": symbol,
        "event_date": event_date,
        "details": details or {},
    }
    return {
        "finding_id": sha256_hexdigest(identity),
        **identity,
        "resolution": resolution,
    }


def _resolution(status: str, key: str, decision: str) -> dict[str, Any]:
    value = {"status": status, "resolution_key": key, "decision": decision}
    return {**value, "resolution_fingerprint": sha256_hexdigest(value)}


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value))


def _number(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value, "f").rstrip("0").rstrip(".")


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _atomic_write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_bytes(payload)
    os.replace(temporary, path)
