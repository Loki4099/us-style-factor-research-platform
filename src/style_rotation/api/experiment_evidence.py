"""Complete, read-only evidence archive for one ephemeral experiment task."""

from __future__ import annotations

import hashlib
import io
import json
import uuid
import zipfile
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.runtime import ExperimentRuntimeError, ExperimentTaskSnapshot
from style_rotation.factor.materialization import load_factor_dataset
from style_rotation.model.runtime import ModelRuntimeResult
from style_rotation.signal.materialization import load_signal_axes

_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)


def experiment_evidence_archive(
    snapshot: ExperimentTaskSnapshot,
) -> tuple[bytes, str]:
    """Return a deterministic ZIP containing every auditable runtime projection."""

    result = snapshot.result
    if snapshot.status not in {"completed", "incomplete"} or result is None:
        raise ExperimentRuntimeError("experiment_evidence_is_not_available")

    members: dict[str, bytes] = {}
    factor_files: list[dict[str, object]] = []
    factor_dataset_keys = tuple(sorted({item.dataset_key for item in result.factors.datasets}))
    for dataset_key in factor_dataset_keys:
        datasets = result.factors.datasets_for(dataset_key)
        name = f"factors/{_safe(dataset_key)}.parquet"
        frame = load_factor_dataset(result.factors, dataset_key)
        members[name] = _parquet_bytes(frame)
        factor_files.append(
            {
                "dataset_key": dataset_key,
                "definitions": [
                    {
                        "factor_definition_id": item.factor_definition_id,
                        "dataset_revision_id": item.dataset_revision_id,
                        "factor_series_id": item.factor_series_id,
                        "factor_series_revision_id": item.factor_series_revision_id,
                        "revision_fingerprint": item.revision_fingerprint,
                    }
                    for item in datasets
                ],
                "row_count": len(frame),
                "archive_member": name,
            }
        )

    signal_files: list[dict[str, object]] = []
    for axis, frame in load_signal_axes(result.signals).items():
        name = f"signals/{axis}.parquet"
        members[name] = _parquet_bytes(frame)
        signal_files.append(
            {
                "axis": axis,
                "row_count": len(frame),
                "archive_member": name,
            }
        )
    signal_manifest_name = "signals/source-manifest.json"
    members[signal_manifest_name] = result.signals.manifest_path.read_bytes()

    model_records: list[dict[str, object]] = []
    for model in result.models:
        stem = _safe(model.request.model_member_id)
        score_name = f"models/{stem}/scores.parquet"
        training_name = f"models/{stem}/training-context.parquet"
        members[score_name] = _parquet_bytes(model.scores)
        members[training_name] = _parquet_bytes(_training_context_frame(model))
        model_records.append(
            {
                "model_member_id": model.request.model_member_id,
                "score_dataset_id": model.score_dataset_id,
                "score_fingerprint": model.score_fingerprint,
                "request": asdict(model.request),
                "training_context_id": model.training_context.training_context_id,
                "training_context_fingerprint": (
                    model.training_context.training_context_fingerprint
                ),
                "feature_schema_id": model.training_context.feature_schema_id,
                "population_policy_id": model.training_context.population_policy_id,
                "ordered_signal_definition_ids": (
                    model.training_context.ordered_signal_definition_ids
                ),
                "folds": [asdict(item) for item in model.folds],
                "fitted_states": [asdict(item) for item in model.fitted_states],
                "stats": asdict(model.stats),
                "score_archive_member": score_name,
                "training_context_archive_member": training_name,
            }
        )

    branch_records: list[dict[str, object]] = []
    for cell in result.cells:
        run_id = str(cell.experiment_run_id)
        stem = f"branches/{run_id}"
        target_name = f"{stem}/strategy-targets.parquet"
        decision_name = f"{stem}/strategy-decisions.json"
        path_name = f"{stem}/daily-path.parquet"
        trade_name = f"{stem}/trades.parquet"
        holdings_name = f"{stem}/holdings.parquet"
        windows_name = f"{stem}/evaluation-windows.parquet"
        metrics_name = f"{stem}/evaluation-metrics.parquet"
        members[target_name] = _parquet_bytes(cell.strategy.targets)
        members[decision_name] = _json_bytes([asdict(item) for item in cell.strategy.decisions])
        members[path_name] = _parquet_bytes(cell.backtest.daily_path)
        members[trade_name] = _parquet_bytes(cell.backtest.trades)
        members[holdings_name] = _parquet_bytes(cell.backtest.holdings)
        members[windows_name] = _parquet_bytes(cell.evaluation.windows)
        members[metrics_name] = _parquet_bytes(cell.evaluation.metrics)
        timing_members = {}
        if cell.timing is not None:
            timing_name = f"{stem}/market-timing.json"
            members[timing_name] = _json_bytes(
                {
                    "method": cell.timing.method.model_dump(mode="json"),
                    "input_binding": cell.timing.stream.binding.model_dump(mode="json"),
                    "events": [item.model_dump(mode="json") for item in cell.timing.stream.events],
                    "decisions": [asdict(item) for item in cell.timing.decisions],
                    "parent_target_fingerprint": cell.timing.parent_target_fingerprint,
                    "fingerprint": cell.timing.fingerprint,
                }
            )
            timing_members["market_timing"] = timing_name
        branch_records.append(
            {
                "experiment_run_id": cell.experiment_run_id,
                "strategy_id": cell.strategy.strategy_id,
                "strategy_target_dataset_id": cell.strategy.target_dataset_id,
                "strategy_target_fingerprint": cell.strategy.target_fingerprint,
                "strategy_request": asdict(cell.strategy.request),
                "schedule_id": cell.strategy.schedule.schedule_id,
                "schedule_key": cell.strategy.schedule.schedule_key,
                "backtest_result_id": cell.backtest.result_id,
                "backtest_result_fingerprint": cell.backtest.result_fingerprint,
                "cost_profile_key": cell.backtest.request.cost_profile_key,
                "evaluation_id": cell.evaluation.evaluation_id,
                "evaluation_fingerprint": cell.evaluation.evaluation_fingerprint,
                "quality_status": cell.evaluation.quality_status,
                "execution_stats": asdict(cell.backtest.stats),
                "archive_members": {
                    **timing_members,
                    "strategy_targets": target_name,
                    "strategy_decisions": decision_name,
                    "daily_path": path_name,
                    "trades": trade_name,
                    "holdings": holdings_name,
                    "evaluation_windows": windows_name,
                    "evaluation_metrics": metrics_name,
                },
            }
        )

    file_records = [
        {
            "path": name,
            "byte_count": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }
        for name, payload in sorted(members.items())
    ]
    model_requests = tuple(model.request for model in result.models)
    raw_identity = all(
        item.family_key == "single_signal_identity"
        and item.target_key is None
        and item.training_preset_key is None
        for item in model_requests
    )
    manifest_core: dict[str, object] = {
        "schema": "migratory_bird.experiment_evidence_archive.v0.24.1",
        "task_id": result.task_id,
        "task_status": snapshot.status,
        "plan_fingerprint": result.plan_fingerprint,
        "contract_version": result.context.contract_version,
        "contract_release_sha256": result.context.contract_release_sha256,
        "run_context": result.context.identity_document(),
        "factor_materialization_id": result.factors.materialization_id,
        "factor_registry_fingerprint": result.factors.factor_registry_fingerprint,
        "factor_files": factor_files,
        "signal_materialization_id": result.signals.materialization_id,
        "signal_dataset_id": result.signals.dataset_id,
        "signal_source_manifest": signal_manifest_name,
        "signal_files": signal_files,
        "models": model_records,
        "branches": branch_records,
        "branch_failures": [asdict(item) for item in result.branch_failures],
        "raw_single_factor_contract": {
            "research_arm": "RAW_SINGLE_FACTOR" if raw_identity else None,
            "execution_mode": "deterministic" if raw_identity else None,
            "model_family": "single_signal_identity" if raw_identity else None,
            "target_key": None,
            "direction_applied": False if raw_identity else None,
            "fitted_state_count": sum(len(item.fitted_states) for item in result.models),
            "identity_signed_view_direction": 1 if raw_identity else None,
            "identity_signed_view_is_no_op": True if raw_identity else None,
        },
        "files": file_records,
    }
    manifest_fingerprint = sha256_hexdigest(manifest_core)
    manifest = {
        **manifest_core,
        "manifest_fingerprint": manifest_fingerprint,
    }
    members["manifest.json"] = _json_bytes(manifest)
    return _zip_bytes(members), manifest_fingerprint


def _training_context_frame(model: ModelRuntimeResult) -> pd.DataFrame:
    context = model.training_context
    row_count = len(context.row_sessions)
    frame = pd.DataFrame(
        {
            "session_date": pd.to_datetime(context.row_sessions),
            "session_ordinal": context.row_session_ordinals,
            "security_sid": [str(item) for item in context.row_security_sids],
        }
    )
    features = np.asarray(context.features)
    known_at = np.asarray(context.feature_known_at)
    missing = np.asarray(context.feature_missing_reasons, dtype=object)
    for index, definition_id in enumerate(context.ordered_signal_definition_ids):
        prefix = f"feature_{index:03d}"
        frame[f"{prefix}_definition_id"] = definition_id
        frame[f"{prefix}_value"] = features[:, index]
        frame[f"{prefix}_known_at"] = _matrix_column(known_at, index, row_count)
        frame[f"{prefix}_missing_reason"] = _matrix_column(missing, index, row_count)
    if context.target_values is not None:
        frame["target_value"] = context.target_values
        frame["target_exit_ordinal"] = context.target_exit_ordinals
        frame["target_maturity_ordinal"] = context.target_maturity_ordinals
        frame["target_missing_reason"] = context.target_missing_reasons
    return frame


def _matrix_column(values: np.ndarray, index: int, row_count: int) -> np.ndarray:
    if values.ndim == 2:
        return values[:, index]
    if values.ndim == 1 and len(values) == row_count:
        return values
    raise ExperimentRuntimeError("experiment_evidence_training_context_shape_is_invalid")


def _parquet_bytes(frame: pd.DataFrame) -> bytes:
    target = io.BytesIO()
    frame.to_parquet(target, index=False, compression="zstd")
    return target.getvalue()


def _json_bytes(value: object) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
            default=_json_default,
        ).encode("utf-8")
        + b"\n"
    )


def _json_default(value: object) -> object:
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (uuid.UUID, Path, Decimal)):
        return str(value)
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(f"Unsupported evidence JSON value: {type(value).__name__}")


def _zip_bytes(members: dict[str, bytes]) -> bytes:
    target = io.BytesIO()
    with zipfile.ZipFile(
        target,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
    ) as archive:
        for name, payload in sorted(members.items()):
            info = zipfile.ZipInfo(name, date_time=_ZIP_TIMESTAMP)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, payload, compresslevel=6)
    return target.getvalue()


def _safe(value: object) -> str:
    text = str(value)
    allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
    if not text or any(character not in allowed for character in text):
        raise ExperimentRuntimeError("experiment_evidence_member_identity_is_unsafe")
    return text


__all__ = ["experiment_evidence_archive"]
