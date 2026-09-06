from __future__ import annotations

import uuid
from datetime import date

from pydantic import BaseModel, ConfigDict, Field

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
