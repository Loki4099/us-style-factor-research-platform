from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest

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
        members = connection.execute(
            text(
                """
                SELECT release.asset_registry_release_id,release.artifact_id AS release_artifact_id,
                       release.catalog_version,definition.asset_set_definition_id,
                       definition.set_key,definition.set_type,member.ordinal,
                       security.security_id,security.security_key,security.legacy_asset_id,
                       profile.instrument_type,profile.tradability,profile.maturity,
                       profile.target_maturity
                FROM catalog.asset_registry_release release
                JOIN lineage.artifact release_artifact
                  ON release_artifact.artifact_id=release.artifact_id
                 AND release_artifact.status='published'
                JOIN catalog.asset_set_definition definition
                  ON definition.asset_registry_release_id=release.asset_registry_release_id
                JOIN catalog.asset_set_member member
                  ON member.asset_set_definition_id=definition.asset_set_definition_id
                JOIN catalog.security security ON security.security_id=member.security_id
                JOIN catalog.security_profile profile
                  ON profile.asset_registry_release_id=release.asset_registry_release_id
                 AND profile.security_id=security.security_id
                WHERE definition.set_key=:context
                  AND release.version_number=(
                    SELECT max(latest.version_number)
                    FROM catalog.asset_registry_release latest
                    JOIN lineage.artifact latest_artifact
                      ON latest_artifact.artifact_id=latest.artifact_id
                     AND latest_artifact.status='published'
                  )
                ORDER BY member.ordinal
                """
            ),
            {"context": asset_context_key},
        ).mappings().all()
        if not members:
            raise LookupError(f"Published fixed Asset Context not found: {asset_context_key}")
        if members[0]["set_type"] != "fixed":
            raise ValueError("M3 Graph Workspace currently requires a fixed Asset Context")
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
            "selection_kind": "fixed_asset_set",
            "asset_context_key": asset_context_key,
            "asset_registry_release_id": str(members[0]["asset_registry_release_id"]),
            "asset_registry_artifact_id": str(members[0]["release_artifact_id"]),
            "asset_registry_catalog_version": members[0]["catalog_version"],
            "asset_set_definition_id": str(members[0]["asset_set_definition_id"]),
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
