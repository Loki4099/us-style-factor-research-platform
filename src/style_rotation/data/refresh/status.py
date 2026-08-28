from __future__ import annotations

from typing import Any, cast

from sqlalchemy import Engine, text


def daily_refresh_status(engine: Engine) -> dict[str, object]:
    with engine.connect() as connection:
        runs = tuple(
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT run.data_refresh_run_id,scope.dataset_key,run.target_session,"
                    "run.refresh_mode,run.generation_ordinal,run.status,run.requested_at,"
                    "run.published_at,run.first_root_cause_code,run.first_root_cause_message,"
                    "CASE WHEN run.status='failed' THEN run.requested_at + "
                    "make_interval(secs=>LEAST(21600,900*power(2,"
                    "run.generation_ordinal-1))) END AS next_retry_at "
                    "FROM ops.v023_data_refresh_run run JOIN "
                    "data.v023_refresh_scope_snapshot scope "
                    "ON scope.refresh_scope_snapshot_id=run.refresh_scope_snapshot_id "
                    "ORDER BY run.requested_at DESC LIMIT 20"
                )
            ).mappings()
        )
        channels = tuple(
            dict(row)
            for row in connection.execute(
                text(
                    "SELECT DISTINCT ON (activation.dataset_key,activation.channel_key) "
                    "activation.dataset_key,activation.channel_key,"
                    "activation.sequence_number,activation.dataset_revision_manifest_id,"
                    "activation.dataset_publication_id,activation.gate_assessment_id,"
                    "activation.activated_at,activation.reason,revision.coverage_start,"
                    "revision.coverage_end,revision.quality_status,gate.ranking_eligibility,"
                    "gate.product_eligibility,gate.blocker_count,gate.warning_count FROM "
                    "data.v023_dataset_channel_activation activation JOIN "
                    "data.v023_dataset_revision_manifest revision ON "
                    "revision.dataset_revision_manifest_id="
                    "activation.dataset_revision_manifest_id LEFT JOIN "
                    "data.v022_dataset_gate_assessment gate ON "
                    "gate.dataset_gate_assessment_id=activation.gate_assessment_id "
                    "ORDER BY activation.dataset_key,activation.channel_key,"
                    "activation.sequence_number DESC"
                )
            ).mappings()
        )
        pricing = connection.execute(
            text(
                "SELECT current_pricing_snapshot_id,dataset_key,pricing_session,fetched_at,"
                "provider_key,freshness_status,freshness_reason,observation_count FROM "
                "product.v023_current_pricing_snapshot ORDER BY pricing_session DESC,"
                "fetched_at DESC LIMIT 1"
            )
        ).mappings().one_or_none()
    latest_by_dataset: dict[str, dict[str, object]] = {}
    for row in runs:
        latest_by_dataset.setdefault(str(row["dataset_key"]), row)
    root = next(
        (
            {
                "dataset_key": row["dataset_key"],
                "target_session": row["target_session"],
                "code": row["first_root_cause_code"],
                "message": row["first_root_cause_message"],
            }
            for row in latest_by_dataset.values()
            if row["status"] == "failed" and row["first_root_cause_code"] is not None
        ),
        None,
    )
    return {
        "enabled": True,
        "latest_runs": list(runs),
        "channels": list(channels),
        "current_pricing": dict(pricing) if pricing is not None else None,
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
