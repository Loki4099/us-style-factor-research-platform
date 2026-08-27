from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
from typing import cast

from pydantic import Field, model_validator
from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.factor.library_contracts import StrictModel
from style_rotation.lineage.service import ArtifactService, DependencyInput


class CurrentPriceObservation(StrictModel):
    security_id: uuid.UUID
    provider_symbol: str = Field(min_length=1)
    raw_close: float = Field(gt=0)
    pricing_session: date
    raw_snapshot_artifact_id: uuid.UUID


class CurrentPricingSnapshot(StrictModel):
    schema_version: str = "v0.23.current_pricing_snapshot.v1"
    dataset_key: str = Field(min_length=1)
    pricing_session: date
    fetched_at: datetime
    provider_key: str = Field(min_length=1)
    freshness_status: str
    freshness_reason: str = Field(min_length=1)
    observations: tuple[CurrentPriceObservation, ...]

    @model_validator(mode="after")
    def validate_snapshot(self) -> CurrentPricingSnapshot:
        if self.fetched_at.tzinfo is None:
            raise ValueError("current pricing fetched_at must be timezone-aware")
        if self.freshness_status not in {"fresh", "stale", "failed"}:
            raise ValueError("current pricing freshness status is invalid")
        if not self.observations:
            raise ValueError("current pricing snapshot requires observations")
        identities = [item.security_id for item in self.observations]
        if len(set(identities)) != len(identities):
            raise ValueError("current pricing snapshot contains duplicate securities")
        if any(item.pricing_session != self.pricing_session for item in self.observations):
            raise ValueError("current pricing observations must share one session")
        return self

    @property
    def fingerprint(self) -> str:
        return sha256_hexdigest(self.model_dump(mode="json"))


@dataclass(frozen=True, slots=True)
class CurrentPricingPublication:
    snapshot_id: uuid.UUID
    artifact_id: uuid.UUID
    snapshot_fingerprint: str
    reused: bool


class CurrentPricingPublicationService:
    """Publish current raw closes without exposing them to research returns."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def publish(
        self,
        snapshot: CurrentPricingSnapshot,
        *,
        refresh_run_id: uuid.UUID,
    ) -> CurrentPricingPublication:
        snapshot_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.23:current-pricing:{snapshot.fingerprint}",
        )
        dependencies = tuple(
            DependencyInput(item.raw_snapshot_artifact_id, "raw_price_source", ordinal)
            for ordinal, item in enumerate(snapshot.observations)
        )
        publication = ArtifactService(self._engine).publish(
            artifact_type="v023_current_pricing_snapshot",
            artifact_key=f"{snapshot.dataset_key}:{snapshot.pricing_session.isoformat()}",
            version_number=1,
            semantic_payload={
                "dataset_key": snapshot.dataset_key,
                "pricing_session": snapshot.pricing_session.isoformat(),
                "snapshot_fingerprint": snapshot.fingerprint,
            },
            content_payload=snapshot.model_dump(mode="json"),
            dependencies=dependencies,
            reason="publish independent v0.23 current raw-price snapshot",
            deterministic_artifact_id=True,
            draft_writer=partial(
                self._write,
                snapshot_id=snapshot_id,
                snapshot=snapshot,
                refresh_run_id=refresh_run_id,
            ),
        )
        return CurrentPricingPublication(
            snapshot_id=snapshot_id,
            artifact_id=publication.artifact_id,
            snapshot_fingerprint=snapshot.fingerprint,
            reused=publication.reused,
        )

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        snapshot_id: uuid.UUID,
        snapshot: CurrentPricingSnapshot,
        refresh_run_id: uuid.UUID,
    ) -> None:
        connection.execute(
            text(
                "INSERT INTO product.v023_current_pricing_snapshot ("
                "current_pricing_snapshot_id,artifact_id,data_refresh_run_id,dataset_key,"
                "pricing_session,fetched_at,provider_key,freshness_status,freshness_reason,"
                "snapshot_fingerprint,observation_count) VALUES (:id,:artifact,:run,"
                ":dataset,:session,:fetched,:provider,:freshness,:reason,:fingerprint,:count)"
            ),
            {
                "id": snapshot_id,
                "artifact": artifact_id,
                "run": refresh_run_id,
                "dataset": snapshot.dataset_key,
                "session": snapshot.pricing_session,
                "fetched": snapshot.fetched_at,
                "provider": snapshot.provider_key,
                "freshness": snapshot.freshness_status,
                "reason": snapshot.freshness_reason,
                "fingerprint": snapshot.fingerprint,
                "count": len(snapshot.observations),
            },
        )
        connection.execute(
            text(
                "INSERT INTO product.v023_current_pricing_observation ("
                "current_pricing_snapshot_id,security_id,provider_symbol,raw_close,"
                "pricing_session,raw_snapshot_artifact_id) VALUES (:snapshot,:security,"
                ":symbol,:close,:session,:raw_artifact)"
            ),
            [
                {
                    "snapshot": snapshot_id,
                    "security": item.security_id,
                    "symbol": item.provider_symbol,
                    "close": item.raw_close,
                    "session": item.pricing_session,
                    "raw_artifact": item.raw_snapshot_artifact_id,
                }
                for item in snapshot.observations
            ],
        )


def pricing_snapshot_document(
    snapshot: CurrentPricingSnapshot,
) -> dict[str, object]:
    return cast(dict[str, object], json.loads(snapshot.model_dump_json()))
