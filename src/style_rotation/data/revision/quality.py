from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from typing import Literal

import numpy as np
import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.revision.contracts import DatasetRevisionManifest
from style_rotation.data.total_return import calculate_total_return_ohlc


@dataclass(frozen=True, slots=True)
class RevisionQualityFinding:
    severity: Literal["warning", "blocker"]
    reason_code: str
    partition_key: str | None
    subject_key: str | None
    time_value: date | None
    details: dict[str, object]


@dataclass(frozen=True, slots=True)
class RevisionQualityReport:
    revision_fingerprint: str
    status: Literal["passed", "warning", "blocked"]
    blocker_count: int
    warning_count: int
    checked_partition_count: int
    reused_partition_proof_count: int
    findings: tuple[RevisionQualityFinding, ...]

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(asdict(self))


def assess_dataset_revision(
    *,
    manifest: DatasetRevisionManifest,
    frame: pd.DataFrame,
    expected_time_values: tuple[date, ...] | None = None,
    prior_partition_proofs: dict[str, str] | None = None,
) -> RevisionQualityReport:
    required: set[str] = {manifest.subject_identity, manifest.time_axis}
    if manifest.availability_axis is not None:
        required.add(manifest.availability_axis)
    if manifest.domain == "market_daily_bar":
        required.update({"security_sid", "open_adj", "high_adj", "low_adj", "close_adj"})
    missing_columns = sorted(required.difference(frame.columns))
    if missing_columns:
        raise ValueError(f"revision quality frame is missing columns: {missing_columns}")

    findings: list[RevisionQualityFinding] = []
    subject_axis = manifest.subject_identity
    time_axis = manifest.time_axis
    if "asset_id" in frame.columns:
        findings.append(_finding("blocker", "ambiguous_asset_id_forbidden"))
    if frame.duplicated([subject_axis, time_axis]).any():
        findings.append(_finding("blocker", "duplicate_subject_time"))

    manifest_subjects = {
        subject_key for partition in manifest.partitions for subject_key in partition.subject_keys
    }
    observed_subjects = set(frame[subject_axis].astype(str))
    if manifest_subjects != observed_subjects:
        findings.append(
            _finding(
                "blocker",
                "manifest_subject_scope_mismatch",
                details={
                    "missing_from_frame": tuple(sorted(manifest_subjects - observed_subjects)),
                    "missing_from_manifest": tuple(sorted(observed_subjects - manifest_subjects)),
                },
            )
        )

    time_values = _dates(frame[time_axis], label=time_axis)
    expected_set = (
        None
        if expected_time_values is None
        else {pd.Timestamp(value) for value in expected_time_values}
    )
    if expected_set is not None:
        unexpected = sorted(set(time_values).difference(expected_set))
        if unexpected:
            findings.append(
                _finding(
                    "blocker",
                    "time_not_in_frozen_axis",
                    details={
                        "time_values": tuple(value.date().isoformat() for value in unexpected[:20])
                    },
                )
            )
        for subject_key, rows in frame.groupby(subject_axis, sort=True):
            observed = set(_dates(rows[time_axis], label=time_axis))
            missing = expected_set.difference(observed)
            if missing:
                findings.append(
                    _finding(
                        "blocker",
                        "missing_expected_time",
                        subject_key=str(subject_key),
                        details={"missing_count": len(missing)},
                    )
                )

    if manifest.availability_axis is not None:
        available = pd.DatetimeIndex(
            pd.to_datetime(
                frame[manifest.availability_axis],
                errors="raise",
                utc=True,
            )
        )
        observed = pd.DatetimeIndex(pd.to_datetime(frame[time_axis], errors="raise", utc=True))
        if available.hasnans:
            raise ValueError(f"{manifest.availability_axis} must contain non-null timestamps")
        if (available < observed).any():
            findings.append(_finding("blocker", "availability_precedes_observation"))
    if manifest.domain == "market_daily_bar":
        _assess_market_daily(frame, findings=findings)

    proofs = prior_partition_proofs or {}
    reused = sum(
        proofs.get(item.partition_key) == item.payload_hash for item in manifest.partitions
    )
    blocker_count = sum(item.severity == "blocker" for item in findings)
    warning_count = sum(item.severity == "warning" for item in findings)
    status: Literal["passed", "warning", "blocked"] = (
        "blocked" if blocker_count else "warning" if warning_count else "passed"
    )
    return RevisionQualityReport(
        revision_fingerprint=manifest.revision_fingerprint,
        status=status,
        blocker_count=blocker_count,
        warning_count=warning_count,
        checked_partition_count=len(manifest.partitions) - reused,
        reused_partition_proof_count=reused,
        findings=tuple(findings),
    )


def _assess_market_daily(
    frame: pd.DataFrame,
    *,
    findings: list[RevisionQualityFinding],
) -> None:
    required = {
        "listing_sid",
        "security_sid",
        "session_date",
        "currency",
        "open_provider_split_normalized",
        "high_provider_split_normalized",
        "low_provider_split_normalized",
        "close_provider_split_normalized",
        "volume_provider_split_normalized",
        "close_as_traded",
        "cash_dividend",
        "capital_gain_distribution",
        "split_ratio",
        "period_return",
        "total_return_index",
        "adjustment_factor",
        "open_adj",
        "high_adj",
        "low_adj",
        "close_adj",
        "source_as_of_at",
        "source_row_fingerprint",
    }
    missing = sorted(required.difference(frame.columns))
    if missing:
        findings.append(
            _finding("blocker", "market_daily_schema_missing", details={"fields": missing})
        )
        return
    if "provider_adj_close_evidence" in frame.columns:
        findings.append(_finding("blocker", "provider_adjusted_close_crossed_canonical_boundary"))
    identity_pairs = frame[["listing_sid", "security_sid"]].drop_duplicates()
    if identity_pairs.duplicated("listing_sid").any():
        findings.append(_finding("blocker", "listing_maps_to_multiple_securities"))
    if "security_distribution_value" in frame:
        noncash = pd.to_numeric(frame.security_distribution_value, errors="coerce")
        malformed = frame.security_distribution_value.notna() & noncash.isna()
        if malformed.any() or (noncash.dropna() < 0).any() or not np.isfinite(noncash.dropna()).all():
            findings.append(_finding("blocker", "invalid_security_distribution_value"))
        marked = frame.get("distribution_revision_id", pd.Series(None, index=frame.index)).notna()
        if (noncash.fillna(0).gt(0) & ~marked).any():
            findings.append(_finding("blocker", "security_distribution_evidence_missing"))
    provider_fields = [
        "open_provider_split_normalized",
        "high_provider_split_normalized",
        "low_provider_split_normalized",
        "close_provider_split_normalized",
    ]
    adjusted_fields = ["open_adj", "high_adj", "low_adj", "close_adj"]
    numeric_fields = [
        *provider_fields,
        "volume_provider_split_normalized",
        "close_as_traded",
        "cash_dividend",
        "capital_gain_distribution",
        "split_ratio",
        "total_return_index",
        "adjustment_factor",
        *adjusted_fields,
    ]
    numeric = frame[numeric_fields].apply(
        pd.to_numeric,
        errors="coerce",
    )
    if numeric.isna().any(axis=None) or not np.isfinite(numeric.to_numpy()).all():
        findings.append(_finding("blocker", "missing_or_nonfinite_market_value"))
        return
    if (numeric[provider_fields + adjusted_fields + ["close_as_traded"]] <= 0).any(axis=None):
        findings.append(_finding("blocker", "nonpositive_market_price"))
    if (numeric["volume_provider_split_normalized"] < 0).any():
        findings.append(_finding("blocker", "negative_volume"))
    if (numeric[["cash_dividend", "capital_gain_distribution", "split_ratio"]] < 0).any(axis=None):
        findings.append(_finding("blocker", "invalid_corporate_action_value"))
    for prefix, fields in (("provider", provider_fields), ("adjusted", adjusted_fields)):
        open_name, high_name, low_name, close_name = fields
        scale = numeric[fields].abs().max(axis=1).clip(lower=1.0)
        tolerance = scale * 1e-12
        invalid = (
            numeric[high_name] + tolerance < numeric[[open_name, close_name, low_name]].max(axis=1)
        ) | (
            numeric[low_name] - tolerance > numeric[[open_name, close_name, high_name]].min(axis=1)
        )
        if invalid.any():
            findings.append(_finding("blocker", f"{prefix}_ohlc_relation_invalid"))
    if not frame["currency"].astype(str).str.fullmatch(r"[A-Z]{3}").all():
        findings.append(_finding("blocker", "invalid_quote_currency"))
    if not frame["source_row_fingerprint"].astype(str).str.fullmatch(r"[0-9a-f]{64}").all():
        findings.append(_finding("blocker", "invalid_source_row_fingerprint"))
    source_times = pd.to_datetime(frame["source_as_of_at"], errors="coerce", utc=True)
    if source_times.isna().any():
        findings.append(_finding("blocker", "invalid_source_as_of_at"))

    formula_failures: list[str] = []
    for listing_sid, rows in frame.groupby("listing_sid", sort=True):
        listing = rows.sort_values("session_date", kind="mergesort")
        try:
            expected = calculate_total_return_ohlc(
                base_session_is_anchor=True,
                security_distribution_value=(listing["security_distribution_value"].fillna(0.0)
                    if "security_distribution_value" in listing else None),
                open_price=listing["open_provider_split_normalized"],
                high_price=listing["high_provider_split_normalized"],
                low_price=listing["low_provider_split_normalized"],
                close_price=listing["close_provider_split_normalized"],
                cash_dividend=listing["cash_dividend"],
                capital_gain_distribution=listing["capital_gain_distribution"],
            )
        except ValueError:
            formula_failures.append(str(listing_sid))
            continue
        observed_arrays = (
            pd.to_numeric(listing["period_return"], errors="coerce").to_numpy(),
            numeric.loc[listing.index, "total_return_index"].to_numpy(),
            numeric.loc[listing.index, "adjustment_factor"].to_numpy(),
            numeric.loc[listing.index, "open_adj"].to_numpy(),
            numeric.loc[listing.index, "high_adj"].to_numpy(),
            numeric.loc[listing.index, "low_adj"].to_numpy(),
            numeric.loc[listing.index, "close_adj"].to_numpy(),
        )
        expected_arrays = (
            expected.period_return,
            expected.total_return_index,
            expected.adjustment_factor,
            expected.open_adjusted,
            expected.high_adjusted,
            expected.low_adjusted,
            expected.close_adjusted,
        )
        if any(
            not np.allclose(observed, wanted, rtol=1e-12, atol=1e-12, equal_nan=True)
            for observed, wanted in zip(observed_arrays, expected_arrays, strict=True)
        ):
            formula_failures.append(str(listing_sid))
    if formula_failures:
        findings.append(
            _finding(
                "blocker",
                "system_total_return_formula_mismatch",
                details={
                    "listing_count": len(formula_failures),
                    "sample": tuple(formula_failures[:20]),
                },
            )
        )


def _dates(values: object, *, label: str) -> pd.DatetimeIndex:
    try:
        result = pd.DatetimeIndex(pd.to_datetime(values, errors="raise"))
    except (TypeError, ValueError) as error:
        raise ValueError(f"{label} must contain valid dates") from error
    if result.hasnans or result.tz is not None or not result.equals(result.normalize()):
        raise ValueError(f"{label} must contain non-null timezone-naive dates")
    return result


def _finding(
    severity: Literal["warning", "blocker"],
    reason_code: str,
    *,
    subject_key: str | None = None,
    time_value: date | None = None,
    details: dict[str, object] | None = None,
) -> RevisionQualityFinding:
    return RevisionQualityFinding(
        severity=severity,
        reason_code=reason_code,
        partition_key=None,
        subject_key=subject_key,
        time_value=time_value,
        details=details or {},
    )
