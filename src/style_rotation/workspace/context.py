"""Current research workspace asset and data-input context."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection, RowMapping

from style_rotation.catalog.asset_selection import (
    ExplicitAssetSelectionService,
    selection_group_for_instrument_type,
)
from style_rotation.core.canonical import sha256_hexdigest

UNCONFIGURED_ASSET_CONTEXT_KEY = "unconfigured"
CANONICAL_MARKET_INPUT = "canonical_market_bars"


class AssetSelectionRejected(ValueError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, object] | None = None,
    ) -> None:
        self.code = code
        self.details = details or {}
        super().__init__(message)


class AssetEnvironmentUnavailable(RuntimeError):
    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        self.details = details or {}
        super().__init__(message)

# Activation pointers advance only after their complete immutable closure is
# published. The v5/Gate5/Cohort11 build is staged; these identify the latest
# complete environment in the formal local research database.
ACTIVE_ASSET_REGISTRY_RELEASE_KEY = "v022_sp500_asset_registry"
FROZEN_SP500_REGISTRY_CATALOG_VERSION = "0.22.3"
ACTIVE_RISK_DATASET_KEY = "us_sp500_historical_daily_free_research_v1"
ACTIVE_RISK_DATASET_VERSION = 5
ACTIVE_BENCHMARK_DATASET_KEY = "us_etf_daily_market_canonical"
ACTIVE_BENCHMARK_DATASET_VERSION = 6
ACTIVE_DATASET_GATE_KEY = "sp500_free_research_v1"
ACTIVE_DATASET_GATE_VERSION = 4
FROZEN_SP500_COHORT_VERSION = 10
ACTIVE_WEEKLY_COHORT_KEY = "sp500_free_research_2007_2026_weekly_v10"
ACTIVE_MONTHLY_COHORT_KEY = "sp500_free_research_2007_2026_monthly_v10"


@dataclass(frozen=True, slots=True)
class ResolvedWorkspaceContext:
    asset_context_document: dict[str, Any]
    resolved_data_binding_document: dict[str, Any]
    asset_context_fingerprint: str
    resolved_data_binding_fingerprint: str


@dataclass(frozen=True, slots=True)
class ActiveV022WorkspaceIdentity:
    """One complete, published v0.22 Registry/Gate/runtime environment."""

    asset_registry_release_id: uuid.UUID
    asset_registry_artifact_id: uuid.UUID
    asset_registry_version_number: int
    asset_registry_catalog_version: str
    asset_registry_as_of_date: date
    universe_history_id: uuid.UUID
    risk_dataset_publication_id: uuid.UUID
    risk_dataset_artifact_id: uuid.UUID
    risk_dataset_key: str
    risk_dataset_version_number: int
    benchmark_dataset_publication_id: uuid.UUID
    benchmark_dataset_artifact_id: uuid.UUID
    benchmark_dataset_key: str
    benchmark_dataset_version_number: int
    dataset_gate_assessment_id: uuid.UUID
    dataset_gate_artifact_id: uuid.UUID


def active_v022_workspace_identity(
    connection: Connection,
) -> ActiveV022WorkspaceIdentity | None:
    """Return the sole complete v0.22 environment, never an arbitrary latest row.

    Registry publication alone is insufficient.  New Drafts and the candidate
    catalog become active only after the exact risk Dataset, Dataset Gate and both
    frequency runtime contracts have all been published.  This prevents a larger
    historical Dataset (for example v4) from winning a coverage-count tie-break.
    """

    rows = (
        connection.execute(
            text(
                """
                SELECT registry.asset_registry_release_id,
                       registry.artifact_id AS asset_registry_artifact_id,
                       registry.version_number AS asset_registry_version_number,
                       registry.catalog_version AS asset_registry_catalog_version,
                       registry.as_of_date AS asset_registry_as_of_date,
                       gate.universe_history_id,
                       risk.dataset_publication_id AS risk_dataset_publication_id,
                       risk.artifact_id AS risk_dataset_artifact_id,
                       risk.dataset_key AS risk_dataset_key,
                       risk.version_number AS risk_dataset_version_number,
                       benchmark.dataset_publication_id AS benchmark_dataset_publication_id,
                       benchmark.artifact_id AS benchmark_dataset_artifact_id,
                       benchmark.dataset_key AS benchmark_dataset_key,
                       benchmark.version_number AS benchmark_dataset_version_number,
                       gate.dataset_gate_assessment_id,
                       gate.artifact_id AS dataset_gate_artifact_id
                  FROM catalog.asset_registry_release registry
                  JOIN lineage.artifact registry_artifact
                    ON registry_artifact.artifact_id=registry.artifact_id
                   AND registry_artifact.status='published'
                  JOIN lineage.artifact_dependency risk_dependency
                    ON risk_dependency.artifact_id=registry.artifact_id
                   AND risk_dependency.role='canonical_market_dataset'
                  JOIN data.dataset_publication risk
                    ON risk.artifact_id=risk_dependency.depends_on_artifact_id
                   AND risk.dataset_key=:risk_dataset_key
                   AND risk.version_number=:risk_dataset_version
                  JOIN lineage.artifact risk_artifact
                    ON risk_artifact.artifact_id=risk.artifact_id
                   AND risk_artifact.status='published'
                  JOIN lineage.artifact_dependency gate_dependency
                    ON gate_dependency.artifact_id=registry.artifact_id
                   AND gate_dependency.role='dataset_gate_assessment'
                  JOIN data.v022_dataset_gate_assessment gate
                    ON gate.artifact_id=gate_dependency.depends_on_artifact_id
                   AND gate.dataset_publication_id=risk.dataset_publication_id
                   AND gate.gate_key=:dataset_gate_key
                   AND gate.version_number=:dataset_gate_version
                   AND gate.ranking_eligibility='rankable_research'
                   AND gate.product_eligibility IN ('eligible','eligible_with_warnings')
                  JOIN lineage.artifact gate_artifact
                    ON gate_artifact.artifact_id=gate.artifact_id
                   AND gate_artifact.status='published'
                  JOIN experiment.v022_evaluation_cohort_version weekly_cohort
                    ON weekly_cohort.universe_history_id=gate.universe_history_id
                   AND weekly_cohort.dataset_publication_id=risk.dataset_publication_id
                   AND weekly_cohort.cohort_key=:weekly_cohort_key
                   AND weekly_cohort.version_number=:cohort_version
                   AND weekly_cohort.frequency='weekly'
                   AND weekly_cohort.research_tier='rankable_research'
                  JOIN lineage.artifact weekly_cohort_artifact
                    ON weekly_cohort_artifact.artifact_id=weekly_cohort.artifact_id
                   AND weekly_cohort_artifact.status='published'
                  JOIN experiment.v022_evaluation_cohort_runtime_contract weekly_runtime
                    ON weekly_runtime.evaluation_cohort_version_id=
                       weekly_cohort.evaluation_cohort_version_id
                   AND weekly_runtime.dataset_gate_assessment_id=
                       gate.dataset_gate_assessment_id
                   AND weekly_runtime.ranking_eligibility='rankable_research'
                  JOIN lineage.artifact weekly_runtime_artifact
                    ON weekly_runtime_artifact.artifact_id=weekly_runtime.artifact_id
                   AND weekly_runtime_artifact.status='published'
                  JOIN experiment.v022_evaluation_cohort_version monthly_cohort
                    ON monthly_cohort.universe_history_id=gate.universe_history_id
                   AND monthly_cohort.dataset_publication_id=risk.dataset_publication_id
                   AND monthly_cohort.cohort_key=:monthly_cohort_key
                   AND monthly_cohort.benchmark_dataset_publication_id=
                       weekly_cohort.benchmark_dataset_publication_id
                   AND monthly_cohort.version_number=:cohort_version
                   AND monthly_cohort.frequency='monthly'
                   AND monthly_cohort.research_tier='rankable_research'
                  JOIN lineage.artifact monthly_cohort_artifact
                    ON monthly_cohort_artifact.artifact_id=monthly_cohort.artifact_id
                   AND monthly_cohort_artifact.status='published'
                  JOIN experiment.v022_evaluation_cohort_runtime_contract monthly_runtime
                    ON monthly_runtime.evaluation_cohort_version_id=
                       monthly_cohort.evaluation_cohort_version_id
                   AND monthly_runtime.dataset_gate_assessment_id=
                       gate.dataset_gate_assessment_id
                   AND monthly_runtime.ranking_eligibility='rankable_research'
                  JOIN lineage.artifact monthly_runtime_artifact
                    ON monthly_runtime_artifact.artifact_id=monthly_runtime.artifact_id
                   AND monthly_runtime_artifact.status='published'
                  JOIN data.dataset_publication benchmark
                    ON benchmark.dataset_publication_id=
                       weekly_cohort.benchmark_dataset_publication_id
                   AND benchmark.dataset_key=:benchmark_dataset_key
                   AND benchmark.version_number=:benchmark_dataset_version
                  JOIN lineage.artifact benchmark_artifact
                    ON benchmark_artifact.artifact_id=benchmark.artifact_id
                   AND benchmark_artifact.status='published'
                 WHERE registry.release_key=:registry_release_key
                   AND registry.catalog_version=:registry_catalog_version
                """
            ),
            {
                "registry_release_key": ACTIVE_ASSET_REGISTRY_RELEASE_KEY,
                "registry_catalog_version": FROZEN_SP500_REGISTRY_CATALOG_VERSION,
                "risk_dataset_key": ACTIVE_RISK_DATASET_KEY,
                "risk_dataset_version": ACTIVE_RISK_DATASET_VERSION,
                "benchmark_dataset_key": ACTIVE_BENCHMARK_DATASET_KEY,
                "benchmark_dataset_version": ACTIVE_BENCHMARK_DATASET_VERSION,
                "dataset_gate_key": ACTIVE_DATASET_GATE_KEY,
                "dataset_gate_version": ACTIVE_DATASET_GATE_VERSION,
                "cohort_version": FROZEN_SP500_COHORT_VERSION,
                "weekly_cohort_key": ACTIVE_WEEKLY_COHORT_KEY,
                "monthly_cohort_key": ACTIVE_MONTHLY_COHORT_KEY,
            },
        )
        .mappings()
        .all()
    )
    if not rows:
        return None
    if len(rows) != 1:
        raise LookupError("Active v0.22 workspace environment identity is not unique")
    row = rows[0]
    return ActiveV022WorkspaceIdentity(
        asset_registry_release_id=row["asset_registry_release_id"],
        asset_registry_artifact_id=row["asset_registry_artifact_id"],
        asset_registry_version_number=int(row["asset_registry_version_number"]),
        asset_registry_catalog_version=str(row["asset_registry_catalog_version"]),
        asset_registry_as_of_date=row["asset_registry_as_of_date"],
        universe_history_id=row["universe_history_id"],
        risk_dataset_publication_id=row["risk_dataset_publication_id"],
        risk_dataset_artifact_id=row["risk_dataset_artifact_id"],
        risk_dataset_key=str(row["risk_dataset_key"]),
        risk_dataset_version_number=int(row["risk_dataset_version_number"]),
        benchmark_dataset_publication_id=row["benchmark_dataset_publication_id"],
        benchmark_dataset_artifact_id=row["benchmark_dataset_artifact_id"],
        benchmark_dataset_key=str(row["benchmark_dataset_key"]),
        benchmark_dataset_version_number=int(row["benchmark_dataset_version_number"]),
        dataset_gate_assessment_id=row["dataset_gate_assessment_id"],
        dataset_gate_artifact_id=row["dataset_gate_artifact_id"],
    )


def require_active_v022_workspace_identity(
    connection: Connection,
) -> ActiveV022WorkspaceIdentity:
    identity = active_v022_workspace_identity(connection)
    if identity is None:
        raise LookupError(
            "Complete published v0.22 Registry/Gate/weekly/monthly runtime environment "
            "not found"
        )
    return identity


def complete_workspace_identity_for_registry(
    connection: Connection,
    asset_registry_release_id: uuid.UUID,
) -> ActiveV022WorkspaceIdentity:
    """Resolve one Registry's exact Dataset/Gate/weekly/monthly closure."""

    row = (
        connection.execute(
            text(
                """
                SELECT registry.asset_registry_release_id,
                       registry.artifact_id AS asset_registry_artifact_id,
                       registry.version_number AS asset_registry_version_number,
                       registry.catalog_version AS asset_registry_catalog_version,
                       registry.as_of_date AS asset_registry_as_of_date,
                       gate.universe_history_id,
                       risk.dataset_publication_id AS risk_dataset_publication_id,
                       risk.artifact_id AS risk_dataset_artifact_id,
                       risk.dataset_key AS risk_dataset_key,
                       risk.version_number AS risk_dataset_version_number,
                       benchmark.dataset_publication_id AS benchmark_dataset_publication_id,
                       benchmark.artifact_id AS benchmark_dataset_artifact_id,
                       benchmark.dataset_key AS benchmark_dataset_key,
                       benchmark.version_number AS benchmark_dataset_version_number,
                       gate.dataset_gate_assessment_id,
                       gate.artifact_id AS dataset_gate_artifact_id
                  FROM catalog.asset_registry_release registry
                  JOIN lineage.artifact registry_artifact
                    ON registry_artifact.artifact_id=registry.artifact_id
                   AND registry_artifact.status='published'
                  JOIN lineage.artifact_dependency risk_dependency
                    ON risk_dependency.artifact_id=registry.artifact_id
                   AND risk_dependency.role='canonical_market_dataset'
                  JOIN data.dataset_publication risk
                    ON risk.artifact_id=risk_dependency.depends_on_artifact_id
                  JOIN lineage.artifact_dependency gate_dependency
                    ON gate_dependency.artifact_id=registry.artifact_id
                   AND gate_dependency.role='dataset_gate_assessment'
                  JOIN data.v022_dataset_gate_assessment gate
                    ON gate.artifact_id=gate_dependency.depends_on_artifact_id
                   AND gate.dataset_publication_id=risk.dataset_publication_id
                   AND gate.ranking_eligibility='rankable_research'
                   AND gate.product_eligibility IN ('eligible','eligible_with_warnings')
                   AND gate.blocker_count=0
                  JOIN lineage.artifact_dependency weekly_dependency
                    ON weekly_dependency.artifact_id=registry.artifact_id
                   AND weekly_dependency.role='weekly_runtime'
                  JOIN experiment.v022_evaluation_cohort_runtime_contract weekly_runtime
                    ON weekly_runtime.artifact_id=weekly_dependency.depends_on_artifact_id
                   AND weekly_runtime.dataset_gate_assessment_id=
                       gate.dataset_gate_assessment_id
                   AND weekly_runtime.ranking_eligibility='rankable_research'
                  JOIN experiment.v022_evaluation_cohort_version weekly_cohort
                    ON weekly_cohort.evaluation_cohort_version_id=
                       weekly_runtime.evaluation_cohort_version_id
                   AND weekly_cohort.frequency='weekly'
                   AND weekly_cohort.universe_history_id=gate.universe_history_id
                   AND weekly_cohort.dataset_publication_id=risk.dataset_publication_id
                  JOIN lineage.artifact_dependency monthly_dependency
                    ON monthly_dependency.artifact_id=registry.artifact_id
                   AND monthly_dependency.role='monthly_runtime'
                  JOIN experiment.v022_evaluation_cohort_runtime_contract monthly_runtime
                    ON monthly_runtime.artifact_id=monthly_dependency.depends_on_artifact_id
                   AND monthly_runtime.dataset_gate_assessment_id=
                       gate.dataset_gate_assessment_id
                   AND monthly_runtime.ranking_eligibility='rankable_research'
                  JOIN experiment.v022_evaluation_cohort_version monthly_cohort
                    ON monthly_cohort.evaluation_cohort_version_id=
                       monthly_runtime.evaluation_cohort_version_id
                   AND monthly_cohort.frequency='monthly'
                   AND monthly_cohort.universe_history_id=gate.universe_history_id
                   AND monthly_cohort.dataset_publication_id=risk.dataset_publication_id
                   AND monthly_cohort.benchmark_dataset_publication_id=
                       weekly_cohort.benchmark_dataset_publication_id
                  JOIN data.dataset_publication benchmark
                    ON benchmark.dataset_publication_id=
                       weekly_cohort.benchmark_dataset_publication_id
                 WHERE registry.asset_registry_release_id=:registry
                """
            ),
            {"registry": asset_registry_release_id},
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        frozen_identity = active_v022_workspace_identity(connection)
        if (
            frozen_identity is not None
            and frozen_identity.asset_registry_release_id == asset_registry_release_id
        ):
            return frozen_identity
        raise LookupError(
            "Asset Registry lacks one exact published Dataset/Gate/weekly/monthly closure"
        )
    return ActiveV022WorkspaceIdentity(
        asset_registry_release_id=row["asset_registry_release_id"],
        asset_registry_artifact_id=row["asset_registry_artifact_id"],
        asset_registry_version_number=int(row["asset_registry_version_number"]),
        asset_registry_catalog_version=str(row["asset_registry_catalog_version"]),
        asset_registry_as_of_date=row["asset_registry_as_of_date"],
        universe_history_id=row["universe_history_id"],
        risk_dataset_publication_id=row["risk_dataset_publication_id"],
        risk_dataset_artifact_id=row["risk_dataset_artifact_id"],
        risk_dataset_key=str(row["risk_dataset_key"]),
        risk_dataset_version_number=int(row["risk_dataset_version_number"]),
        benchmark_dataset_publication_id=row["benchmark_dataset_publication_id"],
        benchmark_dataset_artifact_id=row["benchmark_dataset_artifact_id"],
        benchmark_dataset_key=str(row["benchmark_dataset_key"]),
        benchmark_dataset_version_number=int(row["benchmark_dataset_version_number"]),
        dataset_gate_assessment_id=row["dataset_gate_assessment_id"],
        dataset_gate_artifact_id=row["dataset_gate_artifact_id"],
    )


def complete_workspace_identity_for_catalog_version(
    connection: Connection, catalog_version: str
) -> ActiveV022WorkspaceIdentity:
    """Resolve one published Catalog version without replacing another asset domain."""

    rows = connection.execute(
        text(
            """
            SELECT registry.asset_registry_release_id
              FROM catalog.asset_registry_release registry
              JOIN lineage.artifact artifact ON artifact.artifact_id=registry.artifact_id
               AND artifact.status='published'
             WHERE registry.catalog_version=:catalog_version
            """
        ),
        {"catalog_version": catalog_version},
    ).mappings().all()
    if len(rows) != 1:
        raise LookupError("Published Asset Registry Catalog version is not unique")
    return complete_workspace_identity_for_registry(
        connection, rows[0]["asset_registry_release_id"]
    )


def _resolve_active_market_dataset(
    connection: Connection,
    identity: ActiveV022WorkspaceIdentity,
    legacy_asset_ids: tuple[uuid.UUID, ...],
) -> RowMapping:
    if not legacy_asset_ids or len(legacy_asset_ids) != len(set(legacy_asset_ids)):
        raise ValueError("Workspace assets must contain unique canonical Asset identities")
    rows = (
        connection.execute(
            text(
                """
                WITH candidate_dataset AS (
                    SELECT CAST(:risk_dataset_id AS uuid) AS dataset_publication_id,
                           0 AS priority
                    UNION
                    SELECT CAST(:benchmark_dataset_id AS uuid),0
                    UNION
                    SELECT activation.dataset_publication_id,1
                      FROM data.v023_dataset_channel_activation activation
                      JOIN lineage.artifact activation_artifact
                        ON activation_artifact.artifact_id=
                           activation.activation_artifact_id
                       AND activation_artifact.status='published'
                      JOIN data.v022_dataset_gate_assessment gate
                        ON gate.dataset_gate_assessment_id=
                           activation.gate_assessment_id
                       AND gate.dataset_publication_id=
                           activation.dataset_publication_id
                       AND gate.blocker_count=0
                       AND gate.ranking_eligibility='rankable_research'
                      JOIN lineage.artifact gate_artifact
                        ON gate_artifact.artifact_id=gate.artifact_id
                       AND gate_artifact.status='published'
                     WHERE activation.channel_key='research_consumable'
                ), resolved_coverage AS (
                    SELECT coverage.dataset_publication_id,coverage.asset_id
                      FROM data.dataset_coverage coverage
                    UNION
                    SELECT binding.overlay_dataset_publication_id,
                           base_coverage.asset_id
                      FROM data.v023_dataset_overlay_binding binding
                      JOIN data.dataset_coverage base_coverage
                        ON base_coverage.dataset_publication_id=
                           binding.base_dataset_publication_id
                )
                SELECT publication.dataset_publication_id,publication.artifact_id,
                       publication.dataset_key,publication.version_number,
                       greatest(
                         publication.coverage_start,
                         (SELECT min(session.session_date)
                            FROM catalog.calendar_session session
                           WHERE session.calendar_version_id=
                                 publication.calendar_version_id)
                       ) AS coverage_start,
                       least(
                         publication.coverage_end,
                         (SELECT max(session.session_date)
                            FROM catalog.calendar_session session
                           WHERE session.calendar_version_id=
                                 publication.calendar_version_id)
                       ) AS coverage_end,
                       publication.calendar_version_id,
                       calendar.artifact_id AS calendar_artifact_id,
                       max(candidate.priority) AS consumer_priority
                  FROM candidate_dataset candidate
                  JOIN data.dataset_publication publication
                    ON publication.dataset_publication_id=
                       candidate.dataset_publication_id
                  JOIN lineage.artifact artifact
                    ON artifact.artifact_id=publication.artifact_id
                   AND artifact.status='published'
                  LEFT JOIN catalog.calendar_version calendar
                    ON calendar.calendar_version_id=publication.calendar_version_id
                  JOIN resolved_coverage coverage
                    ON coverage.dataset_publication_id=publication.dataset_publication_id
                 WHERE publication.value_kind='daily_bar'
                   AND coverage.asset_id IN :asset_ids
                 GROUP BY publication.dataset_publication_id,publication.artifact_id,
                          publication.dataset_key,publication.version_number,
                          publication.coverage_start,publication.coverage_end,
                          publication.calendar_version_id,calendar.artifact_id
                HAVING count(DISTINCT coverage.asset_id)=:asset_count
                 ORDER BY consumer_priority DESC,publication.version_number DESC,
                          publication.dataset_publication_id DESC
                 LIMIT 1
                """
            ).bindparams(
                bindparam("asset_ids", expanding=True),
            ),
            {
                "risk_dataset_id": identity.risk_dataset_publication_id,
                "benchmark_dataset_id": identity.benchmark_dataset_publication_id,
                "asset_ids": legacy_asset_ids,
                "asset_count": len(legacy_asset_ids),
            },
        )
        .mappings()
        .all()
    )
    if not rows:
        raise LookupError(
            "No active v0.22 canonical market dataset covers every selected Security"
        )
    return rows[0]


def unconfigured_workspace_context() -> ResolvedWorkspaceContext:
    """Return the honest empty state used by a new Research Round."""

    asset_context = {
        "contract_version": "v0.22.0",
        "selection_kind": "unconfigured",
        "asset_context_key": UNCONFIGURED_ASSET_CONTEXT_KEY,
        "selection_group": "unconfigured",
        "members": [],
    }
    data_binding = {
        "contract_version": "v0.22.0",
        "asset_context_key": UNCONFIGURED_ASSET_CONTEXT_KEY,
        "bindings": [],
    }
    return ResolvedWorkspaceContext(
        asset_context_document=asset_context,
        resolved_data_binding_document=data_binding,
        asset_context_fingerprint=sha256_hexdigest(asset_context),
        resolved_data_binding_fingerprint=sha256_hexdigest(data_binding),
    )


class GraphWorkspaceContextResolver:
    """Resolve readable context choices into exact immutable published identities."""

    def resolve(
        self,
        connection: Connection,
        *,
        asset_context_key: str,
        data_input_keys: tuple[str, ...],
    ) -> ResolvedWorkspaceContext:
        if not asset_context_key.strip():
            raise ValueError("Asset Context key is required")
        if len(data_input_keys) != len(set(data_input_keys)):
            raise ValueError("Data input keys contain duplicates")
        if data_input_keys != (CANONICAL_MARKET_INPUT,):
            raise ValueError(
                "M3 Graph Workspace currently requires canonical_market_bars exactly"
            )
        active = require_active_v022_workspace_identity(connection)
        definition = connection.execute(
            text(
                """
                SELECT release.asset_registry_release_id,release.artifact_id AS release_artifact_id,
                       release.catalog_version,definition.asset_set_definition_id,
                       definition.set_key,definition.set_type
                FROM catalog.asset_registry_release release
                JOIN lineage.artifact release_artifact
                  ON release_artifact.artifact_id=release.artifact_id
                 AND release_artifact.status='published'
                JOIN catalog.asset_set_definition definition
                  ON definition.asset_registry_release_id=release.asset_registry_release_id
                WHERE definition.set_key=:context
                  AND release.asset_registry_release_id=:release
                """
            ),
            {
                "context": asset_context_key,
                "release": active.asset_registry_release_id,
            },
        ).mappings().one_or_none()
        if definition is None:
            raise LookupError(f"Published Asset Context not found: {asset_context_key}")
        dynamic_identity: dict[str, Any] = {}
        if definition["set_type"] == "fixed":
            members = connection.execute(
                text(
                    """
                    SELECT member.ordinal,security.security_id,security.security_key,
                           security.legacy_asset_id,profile.instrument_type,
                           profile.tradability
                      FROM catalog.asset_set_member member
                      JOIN catalog.security security
                        ON security.security_id=member.security_id
                      JOIN catalog.security_profile profile
                        ON profile.asset_registry_release_id=:release
                       AND profile.security_id=security.security_id
                     WHERE member.asset_set_definition_id=:definition
                     ORDER BY member.ordinal
                    """
                ),
                {
                    "release": definition["asset_registry_release_id"],
                    "definition": definition["asset_set_definition_id"],
                },
            ).mappings().all()
            selection_kind = "fixed_asset_set"
        elif definition["set_type"] == "dynamic_methodology":
            snapshot = connection.execute(
                text(
                    """
                    SELECT methodology.universe_methodology_id,
                           methodology.artifact_id AS methodology_artifact_id,
                           history.universe_history_id,
                           history.artifact_id AS history_artifact_id,
                           snapshot.universe_snapshot_id,snapshot.effective_session
                      FROM catalog.universe_methodology methodology
                      JOIN lineage.artifact methodology_artifact
                        ON methodology_artifact.artifact_id=methodology.artifact_id
                       AND methodology_artifact.status='published'
                      JOIN catalog.universe_history history
                        ON history.universe_methodology_id=
                           methodology.universe_methodology_id
                      JOIN lineage.artifact history_artifact
                        ON history_artifact.artifact_id=history.artifact_id
                       AND history_artifact.status='published'
                      JOIN catalog.universe_snapshot snapshot
                        ON snapshot.universe_history_id=history.universe_history_id
                     WHERE methodology.methodology_key=:context
                       AND history.universe_history_id=:history
                     ORDER BY history_artifact.created_at DESC,
                              snapshot.effective_session DESC,
                              snapshot.universe_snapshot_id
                     LIMIT 1
                    """
                ),
                {
                    "context": asset_context_key,
                    "history": active.universe_history_id,
                },
            ).mappings().one_or_none()
            if snapshot is None:
                raise LookupError(
                    f"Published Dynamic Universe Snapshot not found: {asset_context_key}"
                )
            members = connection.execute(
                text(
                    """
                    SELECT member.ordinal,security.security_id,security.security_key,
                           security.legacy_asset_id,profile.instrument_type,
                           profile.tradability
                      FROM catalog.universe_snapshot_member member
                      JOIN catalog.security security
                        ON security.security_id=member.security_id
                      JOIN catalog.security_profile profile
                        ON profile.asset_registry_release_id=:release
                       AND profile.security_id=security.security_id
                     WHERE member.universe_snapshot_id=:snapshot
                     ORDER BY member.ordinal
                    """
                ),
                {
                    "release": definition["asset_registry_release_id"],
                    "snapshot": snapshot["universe_snapshot_id"],
                },
            ).mappings().all()
            selection_kind = "dynamic_universe_snapshot"
            dynamic_identity = {
                "universe_methodology_id": str(snapshot["universe_methodology_id"]),
                "universe_methodology_artifact_id": str(
                    snapshot["methodology_artifact_id"]
                ),
                "universe_history_id": str(snapshot["universe_history_id"]),
                "universe_history_artifact_id": str(snapshot["history_artifact_id"]),
                "universe_snapshot_id": str(snapshot["universe_snapshot_id"]),
                "universe_effective_session": snapshot["effective_session"].isoformat(),
            }
        else:
            raise ValueError("Asset Context type is not executable by v0.22")
        if not members:
            raise LookupError(f"Asset Context has no frozen members: {asset_context_key}")
        if any(row["legacy_asset_id"] is None for row in members):
            raise LookupError("Asset Context contains a Security without canonical Asset identity")
        if any(row["tradability"] == "reference_only" for row in members):
            raise ValueError("Asset Context contains a reference-only Security")

        legacy_asset_ids = tuple(row["legacy_asset_id"] for row in members)
        publication = _resolve_active_market_dataset(connection, active, legacy_asset_ids)

        asset_document: dict[str, Any] = {
            "contract_version": "v0.22.0",
            "selection_kind": selection_kind,
            "asset_context_key": asset_context_key,
            "asset_registry_release_id": str(definition["asset_registry_release_id"]),
            "asset_registry_artifact_id": str(definition["release_artifact_id"]),
            "asset_registry_catalog_version": definition["catalog_version"],
            "asset_set_definition_id": str(definition["asset_set_definition_id"]),
            **dynamic_identity,
            "members": [
                {
                    "ordinal": row["ordinal"],
                    "security_id": str(row["security_id"]),
                    "security_key": row["security_key"],
                    "instrument_type": row["instrument_type"],
                }
                for row in members
            ],
        }
        binding_document: dict[str, Any] = {
            "contract_version": "v0.22.0",
            "bindings": [
                {
                    "input_key": CANONICAL_MARKET_INPUT,
                    "dataset_publication_id": str(publication["dataset_publication_id"]),
                    "dataset_artifact_id": str(publication["artifact_id"]),
                    "dataset_key": publication["dataset_key"],
                    "dataset_version_number": publication["version_number"],
                    "coverage_start": publication["coverage_start"].isoformat(),
                    "coverage_end": publication["coverage_end"].isoformat(),
                    "calendar_version_id": (
                        str(publication["calendar_version_id"])
                        if publication["calendar_version_id"] is not None
                        else None
                    ),
                    "calendar_artifact_id": (
                        str(publication["calendar_artifact_id"])
                        if publication["calendar_artifact_id"] is not None
                        else None
                    ),
                    "security_ids": [str(row["security_id"]) for row in members],
                }
            ],
        }
        return ResolvedWorkspaceContext(
            asset_document,
            binding_document,
            sha256_hexdigest(asset_document),
            sha256_hexdigest(binding_document),
        )

    def resolve_explicit_selection_for_securities(
        self,
        connection: Connection,
        *,
        security_ids: tuple[Any, ...],
        data_input_keys: tuple[str, ...],
        created_by: str,
    ) -> ResolvedWorkspaceContext:
        """Resolve one homogeneous selection through a coverage-qualified environment."""

        if data_input_keys != (CANONICAL_MARKET_INPUT,):
            raise AssetSelectionRejected(
                "selected_asset_unavailable",
                "Asset Selection requires canonical_market_bars exactly",
            )
        try:
            parsed_ids = tuple(
                value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
                for value in security_ids
            )
        except (TypeError, ValueError) as error:
            raise AssetSelectionRejected(
                "selected_asset_unavailable",
                "Asset Selection contains an invalid Security id",
            ) from error
        if len(parsed_ids) < 2 or len(parsed_ids) != len(set(parsed_ids)):
            raise AssetSelectionRejected(
                "selected_asset_unavailable",
                "Asset Selection requires at least two unique Securities",
                details={"security_ids": [str(value) for value in parsed_ids]},
            )

        profile_rows = connection.execute(
            text(
                """
                SELECT DISTINCT security.security_id,security.security_key,
                       security.legacy_asset_id,profile.instrument_type,
                       COALESCE(profile.symbol,security.security_key) AS symbol
                  FROM catalog.security security
                  JOIN catalog.security_profile profile
                    ON profile.security_id=security.security_id
                  JOIN catalog.asset_registry_release registry
                    ON registry.asset_registry_release_id=
                       profile.asset_registry_release_id
                  JOIN lineage.artifact registry_artifact
                    ON registry_artifact.artifact_id=registry.artifact_id
                   AND registry_artifact.status='published'
                 WHERE security.security_id IN :security_ids
                 ORDER BY security.security_id,profile.instrument_type,symbol
                """
            ).bindparams(bindparam("security_ids", expanding=True)),
            {"security_ids": parsed_ids},
        ).mappings().all()
        rows_by_security: dict[uuid.UUID, list[RowMapping]] = {
            security_id: [] for security_id in parsed_ids
        }
        for row in profile_rows:
            rows_by_security.setdefault(row["security_id"], []).append(row)

        missing_ids = [
            str(security_id)
            for security_id, rows in rows_by_security.items()
            if not rows
        ]
        if missing_ids:
            raise AssetSelectionRejected(
                "selected_asset_unavailable",
                "Selected Securities are absent from every published Registry",
                details={"offending_security_ids": missing_ids},
            )

        security_groups: dict[uuid.UUID, str] = {}
        symbols: dict[uuid.UUID, str] = {}
        legacy_asset_ids: list[uuid.UUID] = []
        unsupported_ids: list[str] = []
        for security_id in parsed_ids:
            rows = rows_by_security[security_id]
            groups = {
                group
                for row in rows
                if (
                    group := selection_group_for_instrument_type(
                        str(row["instrument_type"])
                    )
                ) is not None
            }
            legacy_asset_id = rows[0]["legacy_asset_id"]
            if len(groups) != 1 or not isinstance(legacy_asset_id, uuid.UUID):
                unsupported_ids.append(str(security_id))
                continue
            security_groups[security_id] = next(iter(groups))
            symbols[security_id] = str(rows[0]["symbol"])
            legacy_asset_ids.append(legacy_asset_id)
        if unsupported_ids:
            raise AssetSelectionRejected(
                "selected_asset_unavailable",
                "Selected Securities do not have one supported canonical identity",
                details={"offending_security_ids": unsupported_ids},
            )

        selected_groups = sorted(set(security_groups.values()))
        if len(selected_groups) != 1:
            grouped_symbols = {
                group: [
                    symbols[security_id]
                    for security_id in parsed_ids
                    if security_groups[security_id] == group
                ]
                for group in selected_groups
            }
            raise AssetSelectionRejected(
                "asset_selection_mixed_group",
                "Asset Selection cannot mix stocks/ADRs with funds/ETPs",
                details={
                    "groups": selected_groups,
                    "symbols_by_group": grouped_symbols,
                    "security_ids": [str(value) for value in parsed_ids],
                },
            )
        if len(legacy_asset_ids) != len(set(legacy_asset_ids)):
            raise AssetSelectionRejected(
                "selected_asset_unavailable",
                "Selected Securities do not map to unique canonical Assets",
                details={"security_ids": [str(value) for value in parsed_ids]},
            )

        registry_rows = connection.execute(
            text(
                """
                SELECT release.asset_registry_release_id,release.version_number
                  FROM catalog.asset_registry_release release
                  JOIN lineage.artifact artifact
                    ON artifact.artifact_id=release.artifact_id
                   AND artifact.status='published'
                  JOIN catalog.security_profile profile
                    ON profile.asset_registry_release_id=
                       release.asset_registry_release_id
                 WHERE profile.security_id=ANY(:security_ids)
                 GROUP BY release.asset_registry_release_id,release.version_number
                HAVING count(DISTINCT profile.security_id)=:security_count
                 ORDER BY release.version_number DESC,
                          release.asset_registry_release_id DESC
                """
            ),
            {"security_ids": list(parsed_ids), "security_count": len(parsed_ids)},
        ).all()

        qualified: list[tuple[ActiveV022WorkspaceIdentity, RowMapping]] = []
        closure_failures: list[dict[str, str]] = []
        for registry_id, _version in registry_rows:
            try:
                identity = complete_workspace_identity_for_registry(connection, registry_id)
                dataset = _resolve_active_market_dataset(
                    connection,
                    identity,
                    tuple(legacy_asset_ids),
                )
            except LookupError as error:
                if "match multiple active" in str(error):
                    raise AssetEnvironmentUnavailable(
                        "Asset Selection matches multiple datasets in one environment",
                        details={
                            "asset_registry_release_id": str(registry_id),
                            "reason": str(error),
                        },
                    ) from error
                closure_failures.append(
                    {
                        "asset_registry_release_id": str(registry_id),
                        "reason": str(error),
                    }
                )
                continue
            qualified.append((identity, dataset))

        if not qualified:
            raise AssetSelectionRejected(
                "selected_asset_unavailable",
                "No complete published asset environment covers every selected Security",
                details={
                    "selection_group": selected_groups[0],
                    "security_ids": [str(value) for value in parsed_ids],
                    "symbols": [symbols[value] for value in parsed_ids],
                    "candidate_failures": closure_failures,
                },
            )

        identity, _dataset = max(
            qualified,
            key=lambda item: (
                item[0].asset_registry_version_number,
                str(item[0].asset_registry_release_id),
            ),
        )
        return self.resolve_explicit_selection(
            connection,
            asset_registry_release_id=identity.asset_registry_release_id,
            security_ids=parsed_ids,
            data_input_keys=data_input_keys,
            created_by=created_by,
        )

    def resolve_explicit_selection(
        self,
        connection: Connection,
        *,
        asset_registry_release_id: uuid.UUID,
        security_ids: tuple[Any, ...],
        data_input_keys: tuple[str, ...],
        created_by: str,
    ) -> ResolvedWorkspaceContext:
        """Publish and resolve one exact user-selected candidate universe."""
        if data_input_keys != (CANONICAL_MARKET_INPUT,):
            raise ValueError(
                "Explicit Asset Selection currently requires canonical_market_bars exactly"
            )
        active = complete_workspace_identity_for_registry(
            connection, asset_registry_release_id
        )
        parsed_ids = tuple(
            value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
            for value in security_ids
        )
        publication = ExplicitAssetSelectionService().publish(
            connection,
            asset_registry_release_id=asset_registry_release_id,
            security_ids=parsed_ids,
            created_by=created_by,
        )
        rows = connection.execute(
            text(
                """
                SELECT member.ordinal,member.security_id,security.legacy_asset_id
                  FROM workspace.v022_explicit_asset_selection_member member
                  JOIN catalog.security security ON security.security_id=member.security_id
                 WHERE member.explicit_asset_selection_id=:selection
                 ORDER BY member.ordinal
                """
            ),
            {"selection": publication.selection_id},
        ).mappings().all()
        if len(rows) != len(parsed_ids) or any(
            row["legacy_asset_id"] is None for row in rows
        ):
            raise LookupError("Explicit Asset Selection has incomplete canonical identities")
        legacy_asset_ids = tuple(row["legacy_asset_id"] for row in rows)
        dataset = _resolve_active_market_dataset(connection, active, legacy_asset_ids)
        binding_document: dict[str, Any] = {
            "contract_version": "v0.22.0",
            "bindings": [
                {
                    "input_key": CANONICAL_MARKET_INPUT,
                    "dataset_publication_id": str(dataset["dataset_publication_id"]),
                    "dataset_artifact_id": str(dataset["artifact_id"]),
                    "dataset_key": dataset["dataset_key"],
                    "dataset_version_number": dataset["version_number"],
                    "coverage_start": dataset["coverage_start"].isoformat(),
                    "coverage_end": dataset["coverage_end"].isoformat(),
                    "calendar_version_id": (
                        str(dataset["calendar_version_id"])
                        if dataset["calendar_version_id"] is not None
                        else None
                    ),
                    "calendar_artifact_id": (
                        str(dataset["calendar_artifact_id"])
                        if dataset["calendar_artifact_id"] is not None
                        else None
                    ),
                    "security_ids": [str(row["security_id"]) for row in rows],
                }
            ],
        }
        asset_document = publication.asset_context_document
        return ResolvedWorkspaceContext(
            asset_document,
            binding_document,
            sha256_hexdigest(asset_document),
            sha256_hexdigest(binding_document),
        )
