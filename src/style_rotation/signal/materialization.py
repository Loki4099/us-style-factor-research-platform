"""The sole MigratoryBird v0.24 Signal materialization path.

Signals are frequency-neutral, rebuildable projections of one exact Factor
revision. Security-panel signals are cached at their native grain. Context
signals remain one row per session and are broadcast only while a model matrix
is assembled; they are never duplicated into a persistent Security panel.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal, cast

import numpy as np
import pandas as pd

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.expression_runtime import ExpressionRuntime
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.materialization import (
    FactorMaterializationResult,
    load_factor_dataset,
)
from style_rotation.signal.views import CompiledSignalView

SignalAxis = Literal["security_panel", "global_context"]
_SIGNAL_SCHEMA = "v0.24.signal_materialization.v1"
_ROW_COLUMNS = (
    "dataset_id",
    "signal_definition_id",
    "security_sid",
    "session_date",
    "value",
    "missing_reason",
    "known_at",
    "source_factor_dataset_id",
    "transformation_fingerprint",
)
_CONTEXT_COLUMNS = tuple(column for column in _ROW_COLUMNS if column != "security_sid")


class SignalMaterializationError(ValueError):
    """A Signal projection cannot satisfy the frozen v0.24 contract."""


@dataclass(frozen=True, slots=True)
class SignalMaterializationResult:
    materialization_id: str
    dataset_id: uuid.UUID
    cache_directory: Path
    manifest_path: Path
    signal_definition_ids: tuple[str, ...]
    source_factor_dataset_ids: tuple[uuid.UUID, ...]
    materialization_start: date
    materialization_end: date
    security_row_count: int
    context_row_count: int
    reused: bool
    factor_materialization: FactorMaterializationResult

    @property
    def row_count(self) -> int:
        return self.security_row_count + self.context_row_count


class SignalMaterializationService:
    """Build or byte-verify one exact profile-scoped Signal cache."""

    def __init__(self, *, cache_root: Path) -> None:
        self._cache_root = cache_root.resolve()

    def materialize(
        self,
        factor_materialization: FactorMaterializationResult,
        *,
        signal_views: tuple[CompiledSignalView, ...],
    ) -> SignalMaterializationResult:
        if not signal_views:
            raise SignalMaterializationError("signal_materialization_requires_views")
        signal_ids = tuple(item.signal_view_id for item in signal_views)
        if len(signal_ids) != len(set(signal_ids)):
            raise SignalMaterializationError("signal_materialization_views_are_duplicated")
        context = factor_materialization.context
        if not context.factor_dataset_ids:
            raise SignalMaterializationError("signal_materialization_requires_bound_factor_ids")
        if context.factor_dataset_ids != factor_materialization.dataset_revision_ids:
            raise SignalMaterializationError("signal_factor_revision_differs_from_run_context")
        if any(
            item.asset_context_fingerprint != context.signal_asset_context_fingerprint
            for item in signal_views
        ):
            raise SignalMaterializationError("signal_asset_context_differs_from_run_context")

        registry = load_factor_registry()
        definitions = {item.definition_id: item for item in registry.definitions}
        bindings: list[dict[str, object]] = []
        for view in signal_views:
            definition = definitions.get(view.source_definition_id)
            if definition is None:
                raise SignalMaterializationError("signal_source_definition_is_unknown")
            if definition.expression_fingerprint != view.source_expression_fingerprint:
                raise SignalMaterializationError("signal_source_expression_identity_differs")
            axis: SignalAxis = (
                "security_panel" if definition.entity_axis == "security_panel" else "global_context"
            )
            if axis == "global_context" and view.context_broadcast_policy is None:
                raise SignalMaterializationError("signal_context_broadcast_is_not_explicit")
            dataset_key = (
                "factor_value_daily" if axis == "security_panel" else "factor_context_value_daily"
            )
            factor_dataset = factor_materialization.dataset(
                cast(
                    Literal["factor_value_daily", "factor_context_value_daily"],
                    dataset_key,
                ),
                definition_id=definition.definition_id,
            )
            bindings.append(
                {
                    "signal_definition_id": view.signal_view_id,
                    "source_factor_definition_id": view.source_definition_id,
                    "source_factor_expression_fingerprint": view.source_expression_fingerprint,
                    "source_factor_dataset_id": factor_dataset.dataset_revision_id,
                    "ordered_transform_document": view.transform_document,
                    "transformation_fingerprint": view.signal_fingerprint,
                    "axis": axis,
                }
            )
        identity = {
            "schema": _SIGNAL_SCHEMA,
            "usage_profile": context.profile,
            "asset_pool_revision_id": context.asset_pool_revision_id,
            "quality_gate_id": context.quality_gate_id,
            "factor_materialization_id": factor_materialization.materialization_id,
            "source_factor_dataset_ids": factor_materialization.dataset_revision_ids,
            "signal_bindings": tuple(bindings),
            "materialization_session_range": (
                factor_materialization.materialization_start,
                factor_materialization.materialization_end,
            ),
        }
        materialization_id = sha256_hexdigest(identity)
        dataset_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"migratorybird:v0.24:signal-dataset:{materialization_id}",
        )
        target = self._cache_root / materialization_id[:2] / materialization_id
        manifest = _verified_manifest(target, expected_id=materialization_id)
        if manifest is not None:
            return _result(
                target,
                manifest,
                factor_materialization=factor_materialization,
                reused=True,
            )

        security_source = _load_source(
            factor_materialization,
            "factor_value_daily",
            required=any(b["axis"] == "security_panel" for b in bindings),
        )
        context_source = _load_source(
            factor_materialization,
            "factor_context_value_daily",
            required=any(b["axis"] == "global_context" for b in bindings),
        )
        security_rows: list[pd.DataFrame] = []
        context_rows: list[pd.DataFrame] = []
        for view, binding in zip(signal_views, bindings, strict=True):
            source_frame = (
                security_source if binding["axis"] == "security_panel" else context_source
            )
            if source_frame is None:
                raise SignalMaterializationError("signal_context_factor_dataset_is_absent")
            rows = _evaluate_view(
                source_frame,
                view=view,
                dataset_id=dataset_id,
                source_factor_dataset_id=cast(uuid.UUID, binding["source_factor_dataset_id"]),
                axis=cast(SignalAxis, binding["axis"]),
            )
            (security_rows if binding["axis"] == "security_panel" else context_rows).append(rows)
        security_frame = _combine_rows(security_rows, axis="security_panel")
        context_frame = _combine_rows(context_rows, axis="global_context")
        if security_frame.empty and context_frame.empty:
            raise SignalMaterializationError("signal_materialization_produced_no_rows")

        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=f".{materialization_id}.", dir=target.parent))
        try:
            payloads: list[dict[str, object]] = []
            for axis, frame, filename in (
                ("security_panel", security_frame, "security-signals.parquet"),
                ("global_context", context_frame, "context-signals.parquet"),
            ):
                if frame.empty:
                    continue
                path = temporary / filename
                frame.to_parquet(path, index=False, compression="zstd")
                payloads.append(
                    {
                        "axis": axis,
                        "relative_path": filename,
                        "row_count": len(frame),
                        "byte_count": path.stat().st_size,
                        "sha256": _file_sha256(path),
                    }
                )
            manifest = cast(
                dict[str, object],
                json.loads(
                    json.dumps(
                        {
                            **identity,
                            "materialization_id": materialization_id,
                            "dataset_id": str(dataset_id),
                            "signal_definition_ids": signal_ids,
                            "materialization_start": (
                                factor_materialization.materialization_start.isoformat()
                            ),
                            "materialization_end": (
                                factor_materialization.materialization_end.isoformat()
                            ),
                            "security_row_count": len(security_frame),
                            "context_row_count": len(context_frame),
                            "payloads": payloads,
                        },
                        default=str,
                    )
                ),
            )
            (temporary / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                + "\n",
                encoding="utf-8",
            )
            if target.exists():
                existing = _verified_manifest(target, expected_id=materialization_id)
                if existing is None:
                    raise SignalMaterializationError("existing_signal_cache_failed_verification")
                shutil.rmtree(temporary)
                return _result(
                    target,
                    existing,
                    factor_materialization=factor_materialization,
                    reused=True,
                )
            try:
                os.replace(temporary, target)
            except OSError:
                existing = _verified_manifest(target, expected_id=materialization_id)
                if existing is None:
                    raise
                shutil.rmtree(temporary)
                return _result(
                    target, existing, factor_materialization=factor_materialization, reused=True
                )
        except BaseException:
            if temporary.exists():
                shutil.rmtree(temporary)
            raise
        return _result(
            target,
            manifest,
            factor_materialization=factor_materialization,
            reused=False,
        )


def load_signal_rows(
    result: SignalMaterializationResult,
    *,
    axis: SignalAxis,
) -> pd.DataFrame:
    """Load one byte-verified Signal axis in its canonical long form."""

    manifest = _verified_manifest(result.cache_directory, expected_id=result.materialization_id)
    if manifest is None or str(manifest.get("dataset_id")) != str(result.dataset_id):
        raise SignalMaterializationError("signal_result_cache_failed_verification")
    return _load_signal_axis(result, manifest=manifest, axis=axis)


def load_signal_axes(
    result: SignalMaterializationResult,
) -> dict[SignalAxis, pd.DataFrame]:
    """Load both Signal axes after one fail-closed cache verification.

    Model assembly always needs to resolve both possible feature axes.  Verifying
    the complete immutable cache once here avoids hashing every Parquet payload
    twice without weakening the byte-integrity gate.
    """

    manifest = _verified_manifest(result.cache_directory, expected_id=result.materialization_id)
    if manifest is None or str(manifest.get("dataset_id")) != str(result.dataset_id):
        raise SignalMaterializationError("signal_result_cache_failed_verification")
    return {
        "security_panel": _load_signal_axis(result, manifest=manifest, axis="security_panel"),
        "global_context": _load_signal_axis(result, manifest=manifest, axis="global_context"),
    }


def _load_signal_axis(
    result: SignalMaterializationResult,
    *,
    manifest: dict[str, object],
    axis: SignalAxis,
) -> pd.DataFrame:
    payloads = cast(list[dict[str, object]], manifest["payloads"])
    matches = [item for item in payloads if item["axis"] == axis]
    columns = _ROW_COLUMNS if axis == "security_panel" else _CONTEXT_COLUMNS
    if not matches:
        return pd.DataFrame(columns=columns)
    if len(matches) != 1:
        raise SignalMaterializationError("signal_cache_axis_is_duplicated")
    frame = pd.read_parquet(result.cache_directory / cast(str, matches[0]["relative_path"]))
    if tuple(frame.columns) != columns or len(frame) != matches[0]["row_count"]:
        raise SignalMaterializationError("signal_cache_payload_schema_differs")
    return frame


def load_verified_signal_panel(*, cache_root: Path, cache_key: str) -> pd.DataFrame:
    """Load a v0.24 Security Signal cache by its exact materialization id.

    The name remains a read helper while old callers are removed. It accepts
    only the current manifest and exposes permanent ``security_sid`` identities.
    """

    target = cache_root.resolve() / cache_key[:2] / cache_key
    manifest = _verified_manifest(target, expected_id=cache_key)
    if manifest is None:
        raise SignalMaterializationError("signal_cache_is_absent_or_invalid")
    payloads = cast(list[dict[str, object]], manifest["payloads"])
    matches = [item for item in payloads if item["axis"] == "security_panel"]
    if len(matches) != 1:
        raise SignalMaterializationError("signal_security_panel_is_absent")
    return pd.read_parquet(target / cast(str, matches[0]["relative_path"]))


def _load_source(
    materialization: FactorMaterializationResult,
    key: Literal["factor_value_daily", "factor_context_value_daily"],
    *,
    required: bool = True,
) -> pd.DataFrame | None:
    try:
        frame = load_factor_dataset(materialization, key)
    except LookupError:
        if required:
            raise
        return None
    expected = {
        "factor_definition_id",
        "session_date",
        "value",
        "missing_reason",
        "known_at",
    }
    if key == "factor_value_daily":
        expected.add("security_sid")
    if not expected.issubset(frame.columns):
        raise SignalMaterializationError("signal_factor_source_schema_is_incomplete")
    return frame


def _evaluate_view(
    source: pd.DataFrame,
    *,
    view: CompiledSignalView,
    dataset_id: uuid.UUID,
    source_factor_dataset_id: uuid.UUID,
    axis: SignalAxis,
) -> pd.DataFrame:
    local = source.loc[source["factor_definition_id"] == view.source_definition_id].copy()
    if local.empty:
        raise SignalMaterializationError(
            f"signal_factor_source_is_empty:{view.source_definition_id}"
        )
    local["session_date"] = pd.to_datetime(local["session_date"], errors="raise")
    identity = "security_sid" if axis == "security_panel" else "series_key"
    if axis == "global_context":
        local[identity] = "global_context"
    else:
        local[identity] = local[identity].astype(str).str.lower()
    local = local.sort_values([identity, "session_date"], kind="mergesort")
    if local.duplicated([identity, "session_date"]).any():
        raise SignalMaterializationError("signal_factor_source_contains_duplicate_rows")
    index = pd.MultiIndex.from_frame(local[[identity, "session_date"]])
    values = pd.Series(
        pd.to_numeric(local["value"], errors="coerce").to_numpy(dtype="float64"),
        index=index,
    )
    evaluated = ExpressionRuntime({view.source_definition_id: values}).evaluate(view.expression)
    if not isinstance(evaluated, pd.Series) or not evaluated.index.equals(index):
        raise SignalMaterializationError("signal_transform_changed_the_expected_row_grid")
    evaluated = pd.to_numeric(evaluated, errors="coerce").astype("float64")
    evaluated = evaluated.replace([np.inf, -np.inf], np.nan)
    source_reason = local["missing_reason"].astype("object").reset_index(drop=True)
    reason = source_reason.where(source_reason.notna(), "not_computable")
    if any(step.get("transform") == "cross_event" for step in view.transform_document):
        first = local.groupby(identity, sort=False).cumcount() == 0
        reason = reason.where(~first, "insufficient_history")
    finite = evaluated.notna() & np.isfinite(evaluated)
    reason = reason.where(~finite.reset_index(drop=True), None)
    rows = pd.DataFrame(
        {
            "dataset_id": str(dataset_id),
            "signal_definition_id": view.signal_view_id,
            identity: local[identity].to_numpy(),
            "session_date": local["session_date"].to_numpy(),
            "value": evaluated.to_numpy(dtype="float64"),
            "missing_reason": reason.to_numpy(),
            "known_at": pd.to_datetime(local["known_at"], utc=True).to_numpy(),
            "source_factor_dataset_id": str(source_factor_dataset_id),
            "transformation_fingerprint": view.signal_fingerprint,
        }
    )
    if axis == "global_context":
        rows = rows.drop(columns="series_key")
    return rows.loc[:, list(_ROW_COLUMNS if axis == "security_panel" else _CONTEXT_COLUMNS)]


def _combine_rows(rows: list[pd.DataFrame], *, axis: SignalAxis) -> pd.DataFrame:
    columns = _ROW_COLUMNS if axis == "security_panel" else _CONTEXT_COLUMNS
    if not rows:
        return pd.DataFrame(columns=columns)
    frame = pd.concat(rows, ignore_index=True)
    primary_key = ["signal_definition_id", "session_date"]
    if axis == "security_panel":
        primary_key.insert(1, "security_sid")
    if frame.duplicated(primary_key).any():
        raise SignalMaterializationError("signal_materialization_primary_key_is_duplicated")
    value = pd.to_numeric(frame["value"], errors="coerce")
    finite = value.notna() & np.isfinite(value)
    has_reason = frame["missing_reason"].notna()
    if not bool((finite ^ has_reason).all()):
        raise SignalMaterializationError("signal_value_xor_missing_reason_failed")
    sort_columns = ["session_date", "signal_definition_id"]
    if axis == "security_panel":
        sort_columns.insert(1, "security_sid")
    return frame.sort_values(sort_columns, kind="mergesort").reset_index(drop=True)


def _verified_manifest(target: Path, *, expected_id: str) -> dict[str, object] | None:
    path = target / "manifest.json"
    if not path.exists():
        return None
    try:
        manifest = cast(dict[str, object], json.loads(path.read_text(encoding="utf-8")))
        if (
            manifest.get("schema") != _SIGNAL_SCHEMA
            or manifest.get("materialization_id") != expected_id
        ):
            return None
        payloads = cast(list[dict[str, object]], manifest["payloads"])
        if not payloads:
            return None
        for item in payloads:
            relative = Path(cast(str, item["relative_path"]))
            if relative.is_absolute() or ".." in relative.parts:
                return None
            payload = target / relative
            if (
                not payload.exists()
                or payload.stat().st_size != item["byte_count"]
                or _file_sha256(payload) != item["sha256"]
            ):
                return None
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    return manifest


def _result(
    target: Path,
    manifest: dict[str, object],
    *,
    factor_materialization: FactorMaterializationResult,
    reused: bool,
) -> SignalMaterializationResult:
    return SignalMaterializationResult(
        materialization_id=cast(str, manifest["materialization_id"]),
        dataset_id=uuid.UUID(cast(str, manifest["dataset_id"])),
        cache_directory=target,
        manifest_path=target / "manifest.json",
        signal_definition_ids=tuple(cast(list[str], manifest["signal_definition_ids"])),
        source_factor_dataset_ids=tuple(
            uuid.UUID(str(value))
            for value in cast(list[str], manifest["source_factor_dataset_ids"])
        ),
        materialization_start=date.fromisoformat(cast(str, manifest["materialization_start"])),
        materialization_end=date.fromisoformat(cast(str, manifest["materialization_end"])),
        security_row_count=cast(int, manifest["security_row_count"]),
        context_row_count=cast(int, manifest["context_row_count"]),
        reused=reused,
        factor_materialization=factor_materialization,
    )


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "SignalMaterializationError",
    "SignalMaterializationResult",
    "SignalMaterializationService",
    "load_signal_rows",
    "load_verified_signal_panel",
]
