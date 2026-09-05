from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import delete, func, select

from style_rotation.config.settings import get_settings
from style_rotation.factor.library_catalog import load_factor_registry
from style_rotation.factor.revision import (
    FACTOR_SECURITY_BUCKET_COUNT,
    FactorDatasetRevisionManifest,
    factor_manifest_uses_bucket_policy,
    load_factor_manifest,
    resolve_factor_revision,
    verify_factor_revision_objects,
)
from style_rotation.persistence.session import create_postgres_engine
from style_rotation.persistence.v024_schema import V024_METADATA

ROOT = Path(__file__).resolve().parents[1]
FACTOR_ROOT = ROOT / "data" / "v024" / "factor-cache"
SIGNAL_ROOT = ROOT / "data" / "v024" / "signal-cache"
DEFAULT_OUTPUT = ROOT / "reports" / "v0.24" / "wp4-final-acceptance.v0.24.json"

_ARTIFACT = V024_METADATA.tables["lineage.artifact"]
_ARTIFACT_DEPENDENCY = V024_METADATA.tables["lineage.artifact_dependency"]
_DATASET = V024_METADATA.tables["data.dataset_revision"]
_DATASET_LOCATOR = V024_METADATA.tables["data.dataset_object_locator"]
_DATASET_QUALITY = V024_METADATA.tables["data.dataset_quality_assessment"]
_POOL_BINDING = V024_METADATA.tables["data.asset_pool_data_binding"]
_FACTOR_REVISION = V024_METADATA.tables["data.factor_series_revision"]
_FACTOR_INPUT = V024_METADATA.tables["data.factor_series_revision_input"]
_FACTOR_HEAD = V024_METADATA.tables["data.factor_series_head"]

_FACTOR_KEYS = ["factor_definition_id", "session_date", "security_sid"]
_SIGNAL_KEYS = ["signal_definition_id", "session_date", "security_sid"]


def _checksum(frame: pd.DataFrame) -> str:
    return hashlib.sha256(
        pd.util.hash_pandas_object(frame, index=False).values.tobytes()
    ).hexdigest()


def _normalized_factor(
    path: Path,
) -> tuple[FactorDatasetRevisionManifest, pd.DataFrame]:
    manifest = load_factor_manifest(path)
    verify_factor_revision_objects(
        object_root=FACTOR_ROOT / "objects",
        manifest=manifest,
    )
    frame = resolve_factor_revision(
        object_root=FACTOR_ROOT / "objects",
        manifest=manifest,
    )
    return manifest, frame.sort_values(_FACTOR_KEYS, kind="mergesort").reset_index(drop=True)


def _normalized_signal(path: Path) -> pd.DataFrame:
    return (
        pd.read_parquet(path / "security-signals.parquet")
        .sort_values(_SIGNAL_KEYS, kind="mergesort")
        .reset_index(drop=True)
    )


def _contract_comparison(
    previous: pd.DataFrame,
    current: pd.DataFrame,
    *,
    keys: list[str],
    ignored_identity_columns: tuple[str, ...] = (),
) -> dict[str, Any]:
    if len(previous) != len(current):
        raise RuntimeError("WP4 comparison row counts differ")
    for key in keys:
        if not previous[key].equals(current[key]):
            raise RuntimeError(f"WP4 comparison key differs: {key}")
    comparable = [
        item for item in current.columns if item not in ignored_identity_columns
    ]
    if set(comparable) != set(previous.columns) - set(ignored_identity_columns):
        raise RuntimeError("WP4 comparison schemas differ")
    stable_columns = [
        item for item in comparable if item not in {"value", "missing_reason"}
    ]
    differing_stable = [
        item for item in stable_columns if not previous[item].equals(current[item])
    ]
    if differing_stable:
        raise RuntimeError(f"WP4 stable columns differ: {differing_stable}")

    previous_value = previous["value"]
    current_value = current["value"]
    same_value = np.isclose(
        previous_value.to_numpy(),
        current_value.to_numpy(),
        rtol=0,
        atol=0,
        equal_nan=True,
    )
    changed = ~same_value
    correction = (
        changed
        & previous_value.notna().to_numpy()
        & current_value.isna().to_numpy()
        & previous["missing_reason"].isna().to_numpy()
        & current["missing_reason"].eq("insufficient_history").to_numpy()
    )
    if np.any(changed & ~correction):
        raise RuntimeError("WP4 value comparison contains an undeclared semantic drift")
    stable_reason = ~changed
    previous_reason = previous["missing_reason"].fillna("__NULL__")
    current_reason = current["missing_reason"].fillna("__NULL__")
    if not previous_reason.loc[stable_reason].equals(current_reason.loc[stable_reason]):
        raise RuntimeError("WP4 unchanged values changed missing semantics")

    corrected = current.loc[correction, keys]
    counts = (
        corrected.groupby(keys[-1], sort=True).size().astype(int).to_dict()
        if len(corrected)
        else {}
    )
    return {
        "previous_row_checksum": _checksum(previous[comparable]),
        "current_row_checksum": _checksum(current[comparable]),
        "row_count": len(current),
        "exactly_equal_rows": int((~changed).sum()),
        "contract_correction_rows": int(correction.sum()),
        "value_to_value_drift_rows": int(
            (changed & previous_value.notna() & current_value.notna()).sum()
        ),
        "correction": (
            "previous value -> insufficient_history at the first eligible warm-up sessions"
            if np.any(correction)
            else None
        ),
        "corrected_subject_count": len(counts),
        "corrected_rows_by_subject": counts,
    }


def _safe_remove_tree(path: Path, *, root: Path) -> None:
    resolved = path.resolve()
    boundary = root.resolve()
    if resolved == boundary or not resolved.is_relative_to(boundary):
        raise RuntimeError(f"refusing destructive path outside cleanup boundary: {resolved}")
    if resolved.exists():
        try:
            shutil.rmtree(resolved)
        except PermissionError:
            if not resolved.is_dir() or any(resolved.iterdir()):
                raise
            os.chmod(resolved, stat.S_IWRITE)
            resolved.rmdir()


def _safe_unlink(path: Path, *, root: Path) -> None:
    resolved = path.resolve()
    boundary = root.resolve()
    if not resolved.is_relative_to(boundary):
        raise RuntimeError(f"refusing destructive path outside cleanup boundary: {resolved}")
    if resolved.is_file():
        resolved.unlink()


def _head_rows(engine: Any) -> list[dict[str, Any]]:
    statement = (
        select(
            _FACTOR_HEAD.c.usage_profile,
            _FACTOR_HEAD.c.activation_channel,
            _FACTOR_HEAD.c.factor_definition_id,
            _FACTOR_HEAD.c.generation,
            _FACTOR_REVISION,
        )
        .join(
            _FACTOR_REVISION,
            _FACTOR_REVISION.c.factor_series_revision_id
            == _FACTOR_HEAD.c.factor_series_revision_id,
        )
        .order_by(_FACTOR_HEAD.c.factor_definition_id)
    )
    with engine.connect() as connection:
        return [dict(item) for item in connection.execute(statement).mappings()]


def _dataset_can_be_deleted(connection: Any, dataset_id: uuid.UUID) -> uuid.UUID:
    row = connection.execute(
        select(_DATASET).where(_DATASET.c.dataset_revision_id == dataset_id)
    ).mappings().one_or_none()
    if row is None:
        raise RuntimeError(f"legacy Dataset revision is missing: {dataset_id}")
    checks = {
        "child_dataset_revisions": connection.scalar(
            select(func.count())
            .select_from(_DATASET)
            .where(_DATASET.c.parent_revision_id == dataset_id)
        ),
        "asset_pool_bindings": connection.scalar(
            select(func.count()).select_from(_POOL_BINDING).where(
                _POOL_BINDING.c.dataset_revision_id == dataset_id
            )
        ),
        "object_locators": connection.scalar(
            select(func.count()).select_from(_DATASET_LOCATOR).where(
                _DATASET_LOCATOR.c.dataset_revision_id == dataset_id
            )
        ),
        "quality_assessments": connection.scalar(
            select(func.count()).select_from(_DATASET_QUALITY).where(
                _DATASET_QUALITY.c.dataset_revision_id == dataset_id
            )
        ),
        "factor_inputs": connection.scalar(
            select(func.count()).select_from(_FACTOR_INPUT).where(
                _FACTOR_INPUT.c.dataset_revision_id == dataset_id
            )
        ),
        "factor_outputs": connection.scalar(
            select(func.count()).select_from(_FACTOR_REVISION).where(
                _FACTOR_REVISION.c.factor_dataset_revision_id == dataset_id
            )
        ),
    }
    if any(checks.values()):
        raise RuntimeError(f"legacy Dataset revision still has references: {checks}")
    artifact_id = row["artifact_id"]
    incoming = connection.scalar(
        select(func.count()).select_from(_ARTIFACT_DEPENDENCY).where(
            _ARTIFACT_DEPENDENCY.c.depends_on_artifact_id == artifact_id
        )
    )
    if incoming:
        raise RuntimeError("legacy Dataset artifact still has downstream lineage references")
    return artifact_id


def _remove_legacy_datasets(engine: Any, dataset_ids: set[uuid.UUID]) -> list[str]:
    removed: list[str] = []
    immutable_triggers = (
        ("data.dataset_revision_input", "trg_dataset_revision_input_immutable"),
        ("data.dataset_revision_partition", "trg_dataset_revision_partition_immutable"),
        ("data.dataset_revision", "trg_dataset_revision_immutable"),
        ("lineage.artifact", "trg_artifact_immutable"),
    )
    with engine.begin() as connection:
        candidates: list[tuple[uuid.UUID, uuid.UUID]] = []
        for dataset_id in sorted(dataset_ids, key=str):
            exists = connection.scalar(
                select(func.count()).select_from(_DATASET).where(
                    _DATASET.c.dataset_revision_id == dataset_id
                )
            )
            if not exists:
                removed.append(str(dataset_id))
                continue
            candidates.append((dataset_id, _dataset_can_be_deleted(connection, dataset_id)))
        if not candidates:
            return removed
        for table_name, trigger_name in immutable_triggers:
            connection.exec_driver_sql(
                f'ALTER TABLE {table_name} DISABLE TRIGGER "{trigger_name}"'
            )
        deletion = connection.begin_nested()
        try:
            for dataset_id, artifact_id in candidates:
                deleted_dataset = connection.execute(
                    delete(_DATASET).where(_DATASET.c.dataset_revision_id == dataset_id)
                )
                deleted_artifact = connection.execute(
                    delete(_ARTIFACT).where(_ARTIFACT.c.artifact_id == artifact_id)
                )
                if deleted_dataset.rowcount != 1 or deleted_artifact.rowcount != 1:
                    raise RuntimeError("legacy Dataset cleanup was not atomic")
                removed.append(str(dataset_id))
            deletion.commit()
        except Exception:
            deletion.rollback()
            raise
        finally:
            for table_name, trigger_name in reversed(immutable_triggers):
                connection.exec_driver_sql(
                    f'ALTER TABLE {table_name} ENABLE TRIGGER "{trigger_name}"'
                )
    return removed


def _relative(path: Path) -> str:
    return path.resolve().relative_to(ROOT).as_posix()


def run_closeout(*, apply_cleanup: bool, database_url: str) -> dict[str, Any]:
    engine = create_postgres_engine(database_url)
    heads = _head_rows(engine)
    if not heads:
        raise RuntimeError("WP4 has no active Factor Series heads")
    head_dataset_ids = {item["factor_dataset_revision_id"] for item in heads}

    active_factors: dict[str, tuple[FactorDatasetRevisionManifest, pd.DataFrame, Path]] = {}
    head_documents: list[dict[str, Any]] = []
    for row in heads:
        path = (FACTOR_ROOT / row["manifest_uri"]).resolve()
        if not path.is_relative_to(FACTOR_ROOT.resolve()):
            raise RuntimeError("active Factor manifest escaped the cache root")
        manifest, frame = _normalized_factor(path)
        if not factor_manifest_uses_bucket_policy(
            manifest,
            bucket_count=FACTOR_SECURITY_BUCKET_COUNT,
        ):
            raise RuntimeError("active Factor head does not use the fixed bucket policy")
        definition_id = row["factor_definition_id"]
        active_factors[definition_id] = (manifest, frame, path)
        head_documents.append(
            {
                "usage_profile": row["usage_profile"],
                "activation_channel": row["activation_channel"],
                "factor_definition_id": definition_id,
                "generation": row["generation"],
                "factor_series_revision_id": str(row["factor_series_revision_id"]),
                "parent_factor_series_revision_id": (
                    str(row["parent_factor_series_revision_id"])
                    if row["parent_factor_series_revision_id"] is not None
                    else None
                ),
                "factor_dataset_revision_id": str(row["factor_dataset_revision_id"]),
                "manifest": _relative(path),
                "partition_count": len(manifest.partitions),
                "row_count": manifest.row_count,
            }
        )

    registry = load_factor_registry()
    history_by_definition = {
        item.definition_id: item.history.required_history_sessions
        for item in registry.definitions
    }
    legacy_manifest_paths = sorted((FACTOR_ROOT / "manifests").rglob("*.json"))
    prior_report: dict[str, Any] = {}
    if DEFAULT_OUTPUT.is_file():
        candidate = json.loads(DEFAULT_OUTPUT.read_text(encoding="utf-8"))
        if candidate.get("schema") == "migratory_bird.wp4_final_acceptance.v0.24":
            prior_report = candidate
    factor_comparisons: list[dict[str, Any]] = []
    legacy_materialization_ids: set[str] = set()
    for path in legacy_manifest_paths:
        manifest, previous = _normalized_factor(path)
        definitions = tuple(item.definition_id for item in manifest.definition_bindings)
        if len(definitions) != 1 or definitions[0] not in active_factors:
            raise RuntimeError("legacy Factor manifest has no unique active Series replacement")
        definition_id = definitions[0]
        current = active_factors[definition_id][1]
        comparison = _contract_comparison(previous, current, keys=_FACTOR_KEYS)
        expected_history = history_by_definition[definition_id]
        correction_counts = comparison["corrected_rows_by_subject"]
        if correction_counts and set(correction_counts.values()) != {expected_history}:
            raise RuntimeError("warm-up correction count differs from the Factor contract")
        factor_comparisons.append(
            {
                "legacy_manifest": _relative(path),
                "active_manifest": _relative(active_factors[definition_id][2]),
                "factor_definition_id": definition_id,
                "required_history_sessions": expected_history,
                **comparison,
            }
        )
        legacy_materialization_ids.add(path.parent.name)
        del previous
    if not factor_comparisons and prior_report.get("factor_comparisons"):
        prior_comparisons = prior_report["factor_comparisons"]
        active_paths = {item["manifest"] for item in head_documents}
        if any(item["active_manifest"] not in active_paths for item in prior_comparisons):
            raise RuntimeError("prior WP4 comparison evidence belongs to another active head")
        factor_comparisons = prior_comparisons
        legacy_materialization_ids.update(
            Path(item["legacy_manifest"]).parent.name for item in prior_comparisons
        )

    signal_manifests: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(SIGNAL_ROOT.rglob("manifest.json")):
        signal_manifests.append((path.parent, json.loads(path.read_text(encoding="utf-8"))))
    active_signals = [
        item
        for item in signal_manifests
        if {uuid.UUID(value) for value in item[1]["source_factor_dataset_ids"]}.issubset(
            head_dataset_ids
        )
    ]
    obsolete_signals = [item for item in signal_manifests if item not in active_signals]
    if not active_signals:
        raise RuntimeError("WP4 has no signal materialization bound to active Factor heads")
    signal_comparisons: list[dict[str, Any]] = []
    removable_signal_paths: list[Path] = []
    legacy_dataset_ids: set[uuid.UUID] = set()
    for path, document in obsolete_signals:
        replacements = [
            item
            for item in active_signals
            if item[1]["signal_definition_ids"] == document["signal_definition_ids"]
            and item[1]["materialization_session_range"]
            == document["materialization_session_range"]
        ]
        if len(replacements) != 1:
            raise RuntimeError("obsolete signal cache has no unique active replacement")
        active_path, _ = replacements[0]
        previous = _normalized_signal(path)
        current = _normalized_signal(active_path)
        comparison = _contract_comparison(
            previous,
            current,
            keys=_SIGNAL_KEYS,
            ignored_identity_columns=("dataset_id", "source_factor_dataset_id"),
        )
        signal_comparisons.append(
            {
                "obsolete_cache": _relative(path),
                "active_cache": _relative(active_path),
                **comparison,
            }
        )
        removable_signal_paths.append(path)
        if document["factor_materialization_id"] in legacy_materialization_ids:
            legacy_dataset_ids.update(
                uuid.UUID(value) for value in document["source_factor_dataset_ids"]
            )
        del previous, current
    compared_signal_paths = {item["obsolete_cache"] for item in signal_comparisons}
    active_signal_paths = {_relative(item[0]) for item in active_signals}
    for item in prior_report.get("signal_comparisons", []):
        if item["obsolete_cache"] in compared_signal_paths:
            continue
        if item["active_cache"] not in active_signal_paths:
            raise RuntimeError("prior signal comparison evidence belongs to another active cache")
        signal_comparisons.append(item)

    cleanup = {
        "applied": apply_cleanup,
        "removed_request_combo_dataset_revision_ids": [],
        "removed_request_combo_manifest_roots": [],
        "removed_obsolete_signal_caches": [],
        "removed_orphan_factor_objects": [],
    }
    if apply_cleanup:
        cleanup["removed_request_combo_dataset_revision_ids"] = _remove_legacy_datasets(
            engine, legacy_dataset_ids
        )
        for path in sorted({item.parent for item in legacy_manifest_paths}):
            cleanup["removed_request_combo_manifest_roots"].append(_relative(path))
            _safe_remove_tree(path, root=FACTOR_ROOT / "manifests")
        if not legacy_manifest_paths:
            cleanup["removed_request_combo_manifest_roots"] = sorted(
                {
                    str(Path(item["legacy_manifest"]).parent).replace("\\", "/")
                    for item in factor_comparisons
                }
            )
        legacy_root = FACTOR_ROOT / "manifests"
        if legacy_root.is_dir() and not any(legacy_root.iterdir()):
            _safe_remove_tree(legacy_root, root=FACTOR_ROOT)
        for path in removable_signal_paths:
            cleanup["removed_obsolete_signal_caches"].append(_relative(path))
            shard = path.parent
            _safe_remove_tree(path, root=SIGNAL_ROOT)
            if shard.is_dir() and not any(shard.iterdir()):
                _safe_remove_tree(shard, root=SIGNAL_ROOT)
        cleanup["removed_obsolete_signal_caches"] = sorted(
            {
                *cleanup["removed_obsolete_signal_caches"],
                *(item["obsolete_cache"] for item in signal_comparisons),
            }
        )
        for shard in sorted(item for item in SIGNAL_ROOT.iterdir() if item.is_dir()):
            if not any(shard.iterdir()):
                _safe_remove_tree(shard, root=SIGNAL_ROOT)

        retained_manifest_paths = sorted((FACTOR_ROOT / "series-manifests").rglob("*.json"))
        referenced_objects = {
            item.relative_object_path
            for path in retained_manifest_paths
            for item in load_factor_manifest(path).partitions
        }
        for path in sorted((FACTOR_ROOT / "objects").rglob("*.parquet")):
            relative = path.relative_to(FACTOR_ROOT / "objects").as_posix()
            if relative not in referenced_objects:
                cleanup["removed_orphan_factor_objects"].append(relative)
                _safe_unlink(path, root=FACTOR_ROOT / "objects")
        for directory in sorted(
            (item for item in (FACTOR_ROOT / "objects").rglob("*") if item.is_dir()),
            key=lambda item: len(item.parts),
            reverse=True,
        ):
            if not any(directory.iterdir()):
                _safe_remove_tree(directory, root=FACTOR_ROOT / "objects")

    remaining_request_manifests = sorted((FACTOR_ROOT / "manifests").rglob("*.json"))
    remaining_signal_manifests = sorted(SIGNAL_ROOT.rglob("manifest.json"))
    remaining_signal_sources = [
        set(json.loads(path.read_text(encoding="utf-8"))["source_factor_dataset_ids"])
        for path in remaining_signal_manifests
    ]
    head_ids_as_text = {str(item) for item in head_dataset_ids}
    if apply_cleanup and (
        remaining_request_manifests
        or any(not item.issubset(head_ids_as_text) for item in remaining_signal_sources)
    ):
        raise RuntimeError("WP4 cleanup left a request-combo or obsolete signal cache")

    with engine.connect() as connection:
        request_combo_rows = connection.scalar(
            select(func.count()).select_from(_DATASET).where(
                _DATASET.c.dataset_revision_id.in_(legacy_dataset_ids)
            )
        ) if legacy_dataset_ids else 0
        revision_count = connection.scalar(
            select(func.count()).select_from(_FACTOR_REVISION)
        )
        head_count = connection.scalar(select(func.count()).select_from(_FACTOR_HEAD))

    return {
        "schema": "migratory_bird.wp4_final_acceptance.v0.24",
        "release_key": "MigratoryBird-v0.24",
        "accepted_at": datetime.now(UTC).isoformat(),
        "status": "passed_with_contract_correction",
        "active_factor_heads": head_documents,
        "factor_comparisons": factor_comparisons,
        "signal_comparisons": signal_comparisons,
        "contract_correction_policy": {
            "accepted_difference": (
                "only the first required-history sessions of newly eligible Securities changed "
                "from a value to insufficient_history"
            ),
            "reason": (
                "the frozen v0.24 Asset/Factor contract requires the eligibility grid and "
                "resets warm-up at the start of a selectable interval"
            ),
            "all_value_to_value_drift_rows": 0,
        },
        "cleanup": cleanup,
        "post_cleanup": {
            "request_combo_manifest_count": len(remaining_request_manifests),
            "request_combo_dataset_revision_count": int(request_combo_rows or 0),
            "active_signal_cache_count": len(remaining_signal_manifests),
            "factor_series_revision_count_including_immutable_lineage": int(
                revision_count or 0
            ),
            "factor_series_head_count": int(head_count or 0),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Finalize and audit MigratoryBird v0.24 WP4")
    parser.add_argument("--apply-cleanup", action="store_true")
    parser.add_argument("--database-url", default=get_settings().database_url)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = run_closeout(
        apply_cleanup=args.apply_cleanup,
        database_url=args.database_url,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    print(f"wrote {args.output.resolve().relative_to(ROOT)}")


if __name__ == "__main__":
    main()
