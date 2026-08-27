from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from typing import Literal

import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.revision.contracts import DatasetRevisionManifest


@dataclass(frozen=True, slots=True)
class RevisionQualityFinding:
    severity: Literal["warning", "blocker"]
    reason_code: str
    partition_key: str | None
    asset_id: str | None
    session_date: date | None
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
    expected_sessions: tuple[date, ...],
    prior_partition_proofs: dict[str, str] | None = None,
) -> RevisionQualityReport:
    required = {"asset_id", "session_date", "open_adj", "high_adj", "low_adj", "close_adj"}
    missing_columns = sorted(required.difference(frame.columns))
    if missing_columns:
        raise ValueError(f"revision quality frame is missing columns: {missing_columns}")
    findings: list[RevisionQualityFinding] = []
    if frame.duplicated(["asset_id", "session_date"]).any():
        findings.append(_finding("blocker", "duplicate_asset_session"))
    sessions = pd.to_datetime(frame["session_date"])
    allowed = {pd.Timestamp(value) for value in expected_sessions}
    unexpected = sorted(set(sessions).difference(allowed))
    if unexpected:
        findings.append(
            _finding(
                "blocker",
                "session_not_in_frozen_calendar",
                details={"sessions": tuple(value.date().isoformat() for value in unexpected[:20])},
            )
        )
    numeric = frame[["open_adj", "high_adj", "low_adj", "close_adj"]].apply(
        pd.to_numeric, errors="coerce"
    )
    if numeric.isna().any(axis=None):
        findings.append(_finding("blocker", "missing_or_non_numeric_ohlc"))
    if (numeric <= 0).any(axis=None):
        findings.append(_finding("blocker", "nonpositive_adjusted_price"))
    relation_invalid = (
        (numeric["high_adj"] < numeric[["open_adj", "close_adj", "low_adj"]].max(axis=1))
        | (numeric["low_adj"] > numeric[["open_adj", "close_adj", "high_adj"]].min(axis=1))
    )
    if relation_invalid.any():
        findings.append(_finding("blocker", "ohlc_relation_invalid"))
    expected_set = {pd.Timestamp(value) for value in expected_sessions}
    for asset_id, rows in frame.groupby("asset_id", sort=True):
        observed = set(pd.to_datetime(rows["session_date"]))
        missing = expected_set.difference(observed)
        if missing:
            findings.append(
                _finding(
                    "warning",
                    "missing_expected_session",
                    asset_id=str(asset_id),
                    details={"missing_count": len(missing)},
                )
            )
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


def _finding(
    severity: Literal["warning", "blocker"],
    reason_code: str,
    *,
    asset_id: str | None = None,
    details: dict[str, object] | None = None,
) -> RevisionQualityFinding:
    return RevisionQualityFinding(
        severity=severity,
        reason_code=reason_code,
        partition_key=None,
        asset_id=asset_id,
        session_date=None,
        details=details or {},
    )
