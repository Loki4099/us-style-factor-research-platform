from __future__ import annotations

from typing import Any, cast

from sqlalchemy import Engine, text


def daily_refresh_status(engine: Engine) -> dict[str, object]:
    """Read only the v0.24 production refresh and Asset Pool heads."""

    with engine.connect() as connection:
        runs = tuple(
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT run.data_refresh_run_id,run.usage_profile,run.status,"
                    "run.requested_at,run.started_at,run.finished_at,"
                    "run.knowledge_cutoff_at,run.plan_fingerprint,run.lease_owner,"
                    "run.lease_expires_at,run.fencing_token,run.summary_document "
                    "FROM ops.data_refresh_run run "
                    "ORDER BY run.requested_at DESC LIMIT 20"
                )
            ).mappings()
        )
        channels = tuple(
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT head.usage_profile,head.activation_channel,head.generation,"
                    "head.asset_pool_revision_id,head.activated_at,release.coverage_start,"
                    "release.coverage_end,release.knowledge_cutoff_at,"
                    "gate.quality_gate_id,gate.admission_status,gate.blocker_count "
                    "FROM data.asset_pool_head head JOIN data.asset_pool_release release "
                    "ON release.asset_pool_revision_id=head.asset_pool_revision_id JOIN "
                    "data.quality_gate_assessment gate ON "
                    "gate.quality_gate_id=release.quality_gate_id "
                    "WHERE head.usage_profile='production_current' "
                    "ORDER BY head.activation_channel"
                )
            ).mappings()
        )
    latest_by_dataset: dict[str, dict[str, object]] = {}
    for row in runs:
        summary_value = row.get("summary_document")
        summary = (
            cast(dict[str, object], summary_value)
            if isinstance(summary_value, dict)
            else {}
        )
        key = str(summary.get("activation_channel", row["plan_fingerprint"]))
        latest_by_dataset.setdefault(key, row)
    root = None
    for key, row in latest_by_dataset.items():
        if row["status"] != "failed":
            continue
        summary_value = row.get("summary_document")
        summary = (
            cast(dict[str, object], summary_value)
            if isinstance(summary_value, dict)
            else {}
        )
        root = {
            "activation_channel": key,
            "code": summary.get("failure_code"),
            "failure": summary.get("failure"),
        }
        break
    return {
        "enabled": True,
        "latest_runs": list(runs),
        "channels": list(channels),
        "current_pricing": None,
        "first_root_cause": root,
    }


def json_safe_refresh_status(document: dict[str, object]) -> dict[str, object]:
    """Kept as a typed seam for CLI and non-FastAPI consumers."""
    converted = _convert(document)
    if not isinstance(converted, dict):
        raise TypeError("refresh status conversion must preserve a mapping")
    return cast(dict[str, object], converted)


def _convert(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _convert(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_convert(item) for item in value]
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value) if value.__class__.__module__ == "uuid" else value
