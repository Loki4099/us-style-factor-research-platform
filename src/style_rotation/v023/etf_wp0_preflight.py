from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from style_rotation.v022.workspace_context import require_active_v022_workspace_identity

LEGACY_ETF_SYMBOLS = frozenset({"IWF", "IWD", "IWO", "IWN", "SPY"})


@dataclass(frozen=True, slots=True)
class LegacyEtfBaseline:
    dataset_publication_id: str
    artifact_id: str
    dataset_key: str
    version_number: int
    coverage_start: str
    coverage_end: str
    row_count: int
    semantic_fingerprint: str
    content_hash: str
    subjects: tuple[str, ...]


def validate_legacy_etf_baseline(row: dict[str, Any], subjects: set[str]) -> None:
    if row.get("status") != "published":
        raise ValueError("active-context ETF baseline is not published")
    if subjects != LEGACY_ETF_SYMBOLS:
        raise ValueError("active-context ETF baseline is not the exact legacy five")
    if row.get("coverage_start") != "2004-12-31":
        raise ValueError("active-context ETF baseline has the wrong coverage start")
    if row.get("coverage_end") != "2026-06-30":
        raise ValueError("active-context ETF baseline has the wrong coverage end")
    if int(row.get("row_count", 0)) != 27_035:
        raise ValueError("active-context ETF baseline has the wrong row count")
    for field in ("semantic_fingerprint", "content_hash"):
        value = row.get(field)
        if not isinstance(value, str) or len(value) != 64:
            raise ValueError(f"active-context ETF baseline has an invalid {field}")


def resolve_legacy_etf_baseline(connection: Connection) -> LegacyEtfBaseline:
    """Resolve the old-five ETF baseline from the complete active data context.

    The publication ID, key, and version are deliberately not constants.  The
    active Registry/Gate/cohort closure selects the exact benchmark publication;
    this function then fails closed unless its published coverage and fingerprints
    are the frozen old-five baseline.
    """

    identity = require_active_v022_workspace_identity(connection)
    row = (
        connection.execute(
            text(
                """
            SELECT p.dataset_publication_id::text,p.artifact_id::text,p.dataset_key,
                   p.version_number,p.coverage_start::text,p.coverage_end::text,
                   p.row_count,a.status,a.semantic_fingerprint,a.content_hash
              FROM data.dataset_publication p
              JOIN lineage.artifact a USING(artifact_id)
             WHERE p.dataset_publication_id=:publication_id
            """
            ),
            {"publication_id": identity.benchmark_dataset_publication_id},
        )
        .mappings()
        .one()
    )
    subjects = set(
        connection.execute(
            text(
                "SELECT subject_key FROM data.dataset_coverage "
                "WHERE dataset_publication_id=:publication_id"
            ),
            {"publication_id": identity.benchmark_dataset_publication_id},
        ).scalars()
    )
    document = dict(row)
    validate_legacy_etf_baseline(document, subjects)
    return LegacyEtfBaseline(
        dataset_publication_id=document["dataset_publication_id"],
        artifact_id=document["artifact_id"],
        dataset_key=document["dataset_key"],
        version_number=int(document["version_number"]),
        coverage_start=document["coverage_start"],
        coverage_end=document["coverage_end"],
        row_count=int(document["row_count"]),
        semantic_fingerprint=document["semantic_fingerprint"],
        content_hash=document["content_hash"],
        subjects=tuple(sorted(subjects)),
    )


def planned_exact20_publications() -> dict[str, dict[str, object]]:
    return {
        "raw_batch": {"key": "us_etf_exact20_yahoo_raw", "version": 1},
        "canonical_dataset": {"key": "us_etf_daily_market_exact20", "version": 1},
        "quality": {"key": "us_etf_exact20_quality", "version": 1},
        "dataset_gate": {"key": "us_etf_exact20_gate", "version": 1},
        "universe": {"key": "us_etf_exact20_universe", "version": 1},
        "weekly_cohort": {"key": "us_etf_exact20_weekly", "version": 1},
        "monthly_cohort": {"key": "us_etf_exact20_monthly", "version": 1},
        "weekly_runtime": {"key": "us_etf_exact20_weekly_runtime", "version": 1},
        "monthly_runtime": {"key": "us_etf_exact20_monthly_runtime", "version": 1},
        "asset_registry": {
            "key": "v022_sp500_asset_registry",
            "catalog_version": "0.23.4",
            "version": 23005,
        },
    }
