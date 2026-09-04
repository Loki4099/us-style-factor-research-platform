from __future__ import annotations

import uuid
from datetime import date

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, text

from style_rotation.core.canonical import sha256_hexdigest


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ResearchAssetMember(_FrozenModel):
    ordinal: int = Field(ge=0)
    security_sid: uuid.UUID
    listing_sid: uuid.UUID
    security_key: str
    name: str
    research_role: str = "member"
    provider_symbol: str
    provider_symbol_valid_from: date | None = None
    provider_symbol_valid_to: date | None = None
    listing_valid_from: date | None = None
    listing_valid_to: date | None = None
    venue_mic: str
    currency: str


class ResearchAssetCollection(_FrozenModel):
    asset_contract_version: str
    collection_key: str
    name: str
    members: tuple[ResearchAssetMember, ...]

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


def load_research_collection(engine: Engine, collection_key: str) -> ResearchAssetCollection:
    """Resolve current membership from the database, never from a contract JSON.

    This reader is intentionally count-agnostic.  The active data release decides
    how many rows exist; the contract only governs their identities and quality.
    """

    with engine.connect() as connection:
        rows = (
            connection.execute(
                text(
                    """
                WITH selected AS (
                    SELECT definition.asset_set_definition_id,
                           definition.asset_registry_release_id,
                           definition.name,release.catalog_version
                      FROM catalog.asset_set_definition definition
                      JOIN catalog.asset_registry_release release
                        ON release.asset_registry_release_id=
                           definition.asset_registry_release_id
                      JOIN lineage.artifact artifact
                        ON artifact.artifact_id=release.artifact_id
                     WHERE definition.set_key=:collection_key
                       AND artifact.status='published'
                     ORDER BY release.version_number DESC
                     LIMIT 1
                )
                SELECT member.ordinal,security.security_id,security.security_key,
                       security.name,profile.symbol,listing.asset_listing_id,
                       listing.venue_mic,listing.currency,listing.valid_from,
                       listing.valid_to,selected.catalog_version,selected.name AS set_name
                  FROM selected
                  JOIN catalog.asset_set_member member
                    ON member.asset_set_definition_id=selected.asset_set_definition_id
                  JOIN catalog.security security
                    ON security.security_id=member.security_id
                  JOIN catalog.security_profile profile
                    ON profile.asset_registry_release_id=
                       selected.asset_registry_release_id
                   AND profile.security_id=security.security_id
                  JOIN LATERAL (
                       SELECT candidate.*
                         FROM catalog.asset_listing candidate
                        WHERE candidate.asset_id=security.legacy_asset_id
                        ORDER BY (candidate.valid_to IS NULL) DESC,
                                 candidate.valid_from DESC NULLS LAST,
                                 candidate.asset_listing_id
                        LIMIT 1
                  ) listing ON true
                 ORDER BY member.ordinal
                """
                ),
                {"collection_key": collection_key},
            )
            .mappings()
            .all()
        )
    if not rows:
        raise LookupError(f"published research collection not found: {collection_key}")
    ordinals = tuple(int(row["ordinal"]) for row in rows)
    if ordinals != tuple(range(len(rows))):
        raise ValueError("database research collection ordinals are not contiguous")
    return ResearchAssetCollection(
        asset_contract_version=f"database:{rows[0]['catalog_version']}",
        collection_key=collection_key,
        name=str(rows[0]["set_name"]),
        members=tuple(
            ResearchAssetMember(
                ordinal=int(row["ordinal"]),
                security_sid=row["security_id"],
                listing_sid=row["asset_listing_id"],
                security_key=str(row["security_key"]),
                name=str(row["name"]),
                provider_symbol=str(row["symbol"]),
                listing_valid_from=row["valid_from"],
                listing_valid_to=row["valid_to"],
                venue_mic=str(row["venue_mic"]),
                currency=str(row["currency"]),
            )
            for row in rows
        ),
    )
