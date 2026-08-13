from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.v022.asset_selection import ExplicitAssetSelectionService

DEFAULT_ASSET_CONTEXT_KEY = "us_style_rotation_4_etf_sample_v1"
CANONICAL_MARKET_INPUT = "canonical_market_bars"


@dataclass(frozen=True, slots=True)
class ResolvedWorkspaceContext:
    asset_context_document: dict[str, Any]
    resolved_data_binding_document: dict[str, Any]
    asset_context_fingerprint: str
    resolved_data_binding_fingerprint: str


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
                  AND release.version_number=(
                    SELECT max(latest.version_number)
                    FROM catalog.asset_registry_release latest
                    JOIN lineage.artifact latest_artifact
                      ON latest_artifact.artifact_id=latest.artifact_id
                     AND latest_artifact.status='published'
                  )
                """
            ),
            {"context": asset_context_key},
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
                     ORDER BY history_artifact.created_at DESC,
                              snapshot.effective_session DESC,
                              snapshot.universe_snapshot_id
                     LIMIT 1
                    """
                ),
                {"context": asset_context_key},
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
        publication = connection.execute(
            text(
                """
                SELECT publication.dataset_publication_id,publication.artifact_id,
                       publication.dataset_key,publication.version_number,
                       publication.coverage_start,publication.coverage_end,
                       publication.calendar_version_id,calendar.artifact_id AS calendar_artifact_id,
                       artifact.created_at
                FROM data.dataset_publication publication
                JOIN lineage.artifact artifact ON artifact.artifact_id=publication.artifact_id
                  AND artifact.status='published'
                LEFT JOIN catalog.calendar_version calendar
                  ON calendar.calendar_version_id=publication.calendar_version_id
                JOIN data.daily_bar bar
                  ON bar.dataset_publication_id=publication.dataset_publication_id
                WHERE publication.value_kind='daily_bar' AND bar.asset_id IN :asset_ids
                GROUP BY publication.dataset_publication_id,publication.artifact_id,
                         publication.dataset_key,publication.version_number,
                         publication.coverage_start,publication.coverage_end,
                         publication.calendar_version_id,calendar.artifact_id,artifact.created_at
                HAVING count(DISTINCT bar.asset_id)=:asset_count
                ORDER BY artifact.created_at DESC,publication.version_number DESC
                LIMIT 1
                """
            ).bindparams(bindparam("asset_ids", expanding=True)),
            {"asset_ids": legacy_asset_ids, "asset_count": len(legacy_asset_ids)},
        ).mappings().one_or_none()
        if publication is None:
            raise LookupError(
                "No published canonical market dataset covers every Asset Context member"
            )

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
        legacy_asset_ids = tuple(row["legacy_asset_id"] for row in rows)
        dataset = connection.execute(
            text(
                """
                SELECT publication.dataset_publication_id,publication.artifact_id,
                       publication.dataset_key,publication.version_number,
                       publication.coverage_start,publication.coverage_end,
                       publication.calendar_version_id,
                       calendar.artifact_id AS calendar_artifact_id,
                       artifact.created_at
                  FROM data.dataset_publication publication
                  JOIN lineage.artifact artifact ON artifact.artifact_id=publication.artifact_id
                   AND artifact.status='published'
                  LEFT JOIN catalog.calendar_version calendar
                    ON calendar.calendar_version_id=publication.calendar_version_id
                  JOIN data.daily_bar bar
                    ON bar.dataset_publication_id=publication.dataset_publication_id
                 WHERE publication.value_kind='daily_bar' AND bar.asset_id IN :asset_ids
                 GROUP BY publication.dataset_publication_id,publication.artifact_id,
                          publication.dataset_key,publication.version_number,
                          publication.coverage_start,publication.coverage_end,
                          publication.calendar_version_id,calendar.artifact_id,
                          artifact.created_at
                HAVING count(DISTINCT bar.asset_id)=:asset_count
                 ORDER BY artifact.created_at DESC,publication.version_number DESC
                 LIMIT 1
                """
            ).bindparams(bindparam("asset_ids", expanding=True)),
            {"asset_ids": legacy_asset_ids, "asset_count": len(rows)},
        ).mappings().one_or_none()
        if dataset is None:
            raise LookupError(
                "No published canonical market dataset covers every selected Security"
            )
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
