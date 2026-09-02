from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Engine, text

from style_rotation.config.current_release import current_release_manifest
from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.experiment.history import ExperimentHistoryService
from style_rotation.runtime.retention_lock import v022_retention_guard
from style_rotation.runtime.source_identity import current_python_source_fingerprint


@dataclass(frozen=True, slots=True)
class LegacyDataPurgeInspection:
    counts: dict[str, int]
    blockers: dict[str, int]
    source_fingerprint: str
    fingerprint: str


class LegacyDataPurgeService:
    """Physically remove legacy Product/Suite rows after all current roots are absent."""

    LEGACY_ARTIFACT_TYPES = (
        "monitoring_policy",
        "portfolio_cell_specification",
        "predictive_cell_specification",
        "product_version",
        "qualification_bundle",
        "research_suite",
        "v021_cell_result",
    )

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def inspect(self) -> LegacyDataPurgeInspection:
        with self._engine.connect() as connection:
            connection.execute(text("SET TRANSACTION READ ONLY"))
            count_sql = {
                "product_enrollment": "SELECT count(*) FROM product.product_enrollment",
                "product_version": "SELECT count(*) FROM product.product_version",
                "monitoring_policy": "SELECT count(*) FROM product.monitoring_policy",
                "qualification_bundle": "SELECT count(*) FROM experiment.qualification_bundle",
                "research_suite": "SELECT count(*) FROM experiment.research_suite",
                "research_draft": "SELECT count(*) FROM workspace.research_draft",
            }
            blocker_sql = {
                "monitoring_snapshot": "SELECT count(*) FROM product.monitoring_snapshot",
                "monitoring_work_item": "SELECT count(*) FROM product.monitoring_work_item",
                "product_alert": "SELECT count(*) FROM product.product_alert",
                "product_review": "SELECT count(*) FROM product.product_review",
                "shadow_runtime": "SELECT count(*) FROM workspace.v022_shadow_runtime_binding",
                "shadow_execution": (
                    "SELECT count(*) FROM "
                    "compatibility.v022_shadow_v021_execution_spec"
                ),
            }
            counts = {key: int(connection.scalar(text(sql)) or 0) for key, sql in count_sql.items()}
            release_cutoff = current_release_manifest().active_instance_started_at
            counts["legacy_artifact"] = int(
                connection.scalar(
                    text(
                        "SELECT count(*) FROM lineage.artifact "
                        "WHERE created_at<:cutoff AND artifact_type=ANY(:types)"
                    ),
                    {"cutoff": release_cutoff, "types": list(self.LEGACY_ARTIFACT_TYPES)},
                )
                or 0
            )
            blockers = {
                key: value
                for key, sql in blocker_sql.items()
                if (value := int(connection.scalar(text(sql)) or 0))
            }
            external_artifact_dependents = int(
                connection.scalar(
                    text(
                        """
                        WITH candidate AS (
                          SELECT artifact_id FROM lineage.artifact
                           WHERE created_at<:cutoff AND artifact_type=ANY(:types)
                        )
                        SELECT count(*) FROM lineage.artifact_dependency dependency
                         WHERE dependency.depends_on_artifact_id IN (
                               SELECT artifact_id FROM candidate)
                           AND dependency.artifact_id NOT IN (
                               SELECT artifact_id FROM candidate)
                        """
                    ),
                    {"cutoff": release_cutoff, "types": list(self.LEGACY_ARTIFACT_TYPES)},
                )
                or 0
            )
            if external_artifact_dependents:
                blockers["external_artifact_dependents"] = external_artifact_dependents
        source_fingerprint = current_python_source_fingerprint()
        fingerprint = sha256_hexdigest(
            {"source": source_fingerprint, "counts": counts, "blockers": blockers}
        )
        return LegacyDataPurgeInspection(counts, blockers, source_fingerprint, fingerprint)

    def execute(self, inspection: LegacyDataPurgeInspection) -> dict[str, int]:
        current = self.inspect()
        if current.fingerprint != inspection.fingerprint:
            raise RuntimeError("legacy data purge inspection is stale")
        if current.blockers:
            raise RuntimeError(f"legacy data purge has protected references: {current.blockers}")
        deleted: dict[str, int] = {}
        with v022_retention_guard(self._engine), self._engine.begin() as connection:
            connection.execute(
                text(
                    "SELECT set_config('style_rotation.legacy_purge',"
                    "'v0.23-legacy-purge',true)"
                )
            )
            connection.execute(
                text(
                    "SELECT set_config('style_rotation.product_purge',"
                    "'v0.23-product-purge',true)"
                )
            )
            connection.execute(
                text(
                    "CREATE TEMP TABLE legacy_purge_artifact ON COMMIT DROP AS "
                    "SELECT artifact_id FROM lineage.artifact "
                    "WHERE created_at<:cutoff AND artifact_type=ANY(:types)"
                ),
                {
                    "cutoff": current_release_manifest().active_instance_started_at,
                    "types": list(self.LEGACY_ARTIFACT_TYPES),
                },
            )
            for table in (
                "workspace.research_draft",
                "product.product_lifecycle_event",
                "product.product_enrollment",
                "product.product_version",
                "product.monitoring_policy",
                "experiment.qualification_bundle",
            ):
                result = connection.execute(text(f"DELETE FROM {table}"))
                deleted[table] = max(int(result.rowcount or 0), 0)
            suite_ids = tuple(
                connection.execute(
                    text(
                        "SELECT research_suite_id FROM experiment.research_suite "
                        "ORDER BY research_suite_id FOR UPDATE"
                    )
                ).scalars()
            )
            deleted_suites = 0
            for suite_id in suite_ids:
                cells = ExperimentHistoryService._suite_cell_artifact_ids(connection, suite_id)
                work = ExperimentHistoryService._lock_work_items(connection, suite_id, cells)
                if ExperimentHistoryService._request_cancellation(connection, work):
                    raise RuntimeError(f"legacy Suite still has live work: {suite_id}")
                ExperimentHistoryService._delete_cells(connection, suite_id, cells, work)
                deleted_suites += max(
                    int(
                        connection.execute(
                            text(
                                "DELETE FROM experiment.research_suite "
                                "WHERE research_suite_id=:suite"
                            ),
                            {"suite": suite_id},
                        ).rowcount
                        or 0
                    ),
                    0,
                )
            deleted["experiment.research_suite"] = deleted_suites
            for table, predicate in (
                (
                    "lineage.artifact_dependency",
                    "artifact_id IN (SELECT artifact_id FROM legacy_purge_artifact) "
                    "OR depends_on_artifact_id IN "
                    "(SELECT artifact_id FROM legacy_purge_artifact)",
                ),
                (
                    "lineage.artifact_invalidation",
                    "artifact_id IN (SELECT artifact_id FROM legacy_purge_artifact) "
                    "OR replacement_artifact_id IN "
                    "(SELECT artifact_id FROM legacy_purge_artifact)",
                ),
                (
                    "lineage.artifact_status_event",
                    "artifact_id IN (SELECT artifact_id FROM legacy_purge_artifact)",
                ),
                (
                    "lineage.lineage_manifest",
                    "root_artifact_id IN (SELECT artifact_id FROM legacy_purge_artifact)",
                ),
                (
                    "lineage.artifact",
                    "artifact_id IN (SELECT artifact_id FROM legacy_purge_artifact)",
                ),
            ):
                result = connection.execute(text(f"DELETE FROM {table} WHERE {predicate}"))
                deleted[table] = max(int(result.rowcount or 0), 0)
        return deleted

    def verify(self) -> dict[str, int | bool]:
        inspection = self.inspect()
        remaining = sum(inspection.counts.values())
        if remaining or inspection.blockers:
            raise RuntimeError(
                f"legacy data purge incomplete: counts={inspection.counts}, "
                f"blockers={inspection.blockers}"
            )
        return {"verified": True, "remaining_rows": remaining}
