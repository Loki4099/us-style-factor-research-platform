from __future__ import annotations

import hashlib
import os
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import Engine, insert, select

from style_rotation.core.canonical import sha256_hexdigest
from style_rotation.data.refresh.planning import (
    DailyRefreshPlan,
    ProviderFetchRequest,
    ProviderRawResponse,
    provider_request,
)
from style_rotation.data.refresh.providers import DailySeriesProviderRegistry
from style_rotation.persistence.v024_schema import V024_METADATA

_ARTIFACT = V024_METADATA.tables["lineage.artifact"]
_DEPENDENCY = V024_METADATA.tables["lineage.artifact_dependency"]
_SOURCE = V024_METADATA.tables["data.source_snapshot"]


@dataclass(frozen=True, slots=True)
class DailyRawSnapshotPublication:
    snapshot_id: uuid.UUID
    artifact_id: uuid.UUID
    payload_hash: str
    storage_uri: str
    reused: bool


class DailyRawSnapshotService:
    """Persist exact provider bytes in the v0.24 Source Snapshot envelope."""

    def __init__(self, engine: Engine, *, object_root: Path) -> None:
        self._engine = engine
        self._root = object_root.resolve()

    def reuse_exact(
        self,
        *,
        provider_key: str,
        request: ProviderFetchRequest,
        observed_after: datetime | None = None,
    ) -> tuple[DailyRawSnapshotPublication, ProviderRawResponse] | None:
        """Reuse recent exact observations, never permanently freeze a request window.

        Six hours covers bounded retry bursts. A new observation after that window
        must reach the provider even when its date range is unchanged.
        """
        observed_after = observed_after or (datetime.now(UTC) - timedelta(hours=6))

        with self._engine.connect() as connection:
            candidates = tuple(
                connection.execute(
                    select(_SOURCE)
                    .where(
                        _SOURCE.c.subject_key == request.subject_key,
                        _SOURCE.c.fetched_at >= observed_after,
                        _SOURCE.c.response_metadata["provider_key"].astext == provider_key,
                        _SOURCE.c.request_parameters["request_fingerprint"].astext
                        == request.request_fingerprint,
                        _SOURCE.c.request_parameters["provider_symbol"].astext
                        == request.provider_symbol,
                        _SOURCE.c.request_parameters["start"].astext == request.start.isoformat(),
                        _SOURCE.c.request_parameters["end_exclusive"].astext
                        == request.end_exclusive.isoformat(),
                    )
                    .order_by(_SOURCE.c.fetched_at.desc())
                    .limit(1)
                ).mappings()
            )
        for row in candidates:
            parameters = dict(row["request_parameters"])
            metadata = dict(row["response_metadata"])
            if (
                metadata.get("provider_key") != provider_key
                or parameters.get("request_fingerprint")
                != request.request_fingerprint
                or parameters.get("provider_symbol") != request.provider_symbol
                or parameters.get("start") != request.start.isoformat()
                or parameters.get("end_exclusive") != request.end_exclusive.isoformat()
            ):
                continue
            target = (self._root / str(row["object_uri"])).resolve()
            if not target.is_relative_to(self._root) or not target.is_file():
                raise ValueError("reusable Source Snapshot object is missing or outside its root")
            payload = target.read_bytes()
            payload_hash = hashlib.sha256(payload).hexdigest()
            if payload_hash != row["content_hash"] or len(payload) != row["byte_count"]:
                raise ValueError("reusable Source Snapshot object failed integrity validation")
            return (
                DailyRawSnapshotPublication(
                    snapshot_id=row["snapshot_id"],
                    artifact_id=row["artifact_id"],
                    payload_hash=payload_hash,
                    storage_uri=str(row["object_uri"]),
                    reused=True,
                ),
                ProviderRawResponse(
                    payload=payload,
                    requested_at=row["requested_at"],
                    fetched_at=row["fetched_at"],
                    as_of_at=row["as_of_at"],
                    response_metadata=metadata,
                    parser_version=str(metadata.get("parser_version", "unknown")),
                ),
            )
        return None

    def publish(
        self,
        *,
        run_id: uuid.UUID,
        provider_key: str,
        request: ProviderFetchRequest,
        response: ProviderRawResponse,
        scope_artifact_id: uuid.UUID,
        subject_identity: str = "listing_sid",
    ) -> DailyRawSnapshotPublication:
        if not response.payload:
            raise ValueError("daily raw snapshot payload is empty")
        if not subject_identity.strip():
            raise ValueError("source snapshot subject identity is empty")
        payload_hash = hashlib.sha256(response.payload).hexdigest()
        relative = Path(payload_hash[:2]) / f"{payload_hash}.raw"
        target = self._root / relative
        _write_verified(target, response.payload, payload_hash)
        request_parameters = {
            "provider_symbol": request.provider_symbol,
            "start": request.start.isoformat(),
            "end_exclusive": request.end_exclusive.isoformat(),
            "request_fingerprint": request.request_fingerprint,
        }
        series_key = str(response.response_metadata.get("series_key", "us_listing_daily_ohlcv"))
        semantic = {
            "run_id": run_id,
            "provider_key": provider_key,
            "series_key": series_key,
            "series_version": 1,
            "subject_identity": subject_identity,
            "subject_key": request.subject_key,
            "requested_at": response.requested_at,
            "fetched_at": response.fetched_at,
            "as_of_at": response.as_of_at,
            "request_parameters": request_parameters,
            "content_hash": payload_hash,
        }
        semantic_fingerprint = sha256_hexdigest(semantic)
        snapshot_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:source-snapshot:{semantic_fingerprint}",
        )
        artifact_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:artifact:source-snapshot:{semantic_fingerprint}",
        )
        dependency_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"MigratoryBird-v0.24:dependency:{artifact_id}:{scope_artifact_id}:refresh_scope",
        )
        with self._engine.begin() as connection:
            existing = connection.scalar(
                select(_SOURCE.c.snapshot_id).where(_SOURCE.c.snapshot_id == snapshot_id)
            )
            if existing is not None:
                return DailyRawSnapshotPublication(
                    snapshot_id=snapshot_id,
                    artifact_id=artifact_id,
                    payload_hash=payload_hash,
                    storage_uri=relative.as_posix(),
                    reused=True,
                )
            if (
                connection.scalar(
                    select(_ARTIFACT.c.artifact_id).where(
                        _ARTIFACT.c.artifact_id == scope_artifact_id
                    )
                )
                is None
            ):
                raise ValueError("Refresh scope artifact is not published in v0.24 lineage")
            connection.execute(
                insert(_ARTIFACT).values(
                    artifact_id=artifact_id,
                    artifact_type="source_snapshot",
                    artifact_key=(
                        f"{series_key}:{request.subject_key}:{request.request_fingerprint[:16]}"
                    ),
                    semantic_fingerprint=semantic_fingerprint,
                    content_hash=payload_hash,
                    storage_uri=relative.as_posix(),
                    metadata_document={
                        "provider_key": provider_key,
                        "parser_version": response.parser_version,
                    },
                    published_at=response.fetched_at,
                )
            )
            connection.execute(
                insert(_DEPENDENCY).values(
                    artifact_dependency_id=dependency_id,
                    artifact_id=artifact_id,
                    depends_on_artifact_id=scope_artifact_id,
                    role="refresh_scope",
                    ordinal=0,
                )
            )
            connection.execute(
                insert(_SOURCE).values(
                    snapshot_id=snapshot_id,
                    artifact_id=artifact_id,
                    content_hash=payload_hash,
                    series_key=series_key,
                    series_version=1,
                    subject_identity=subject_identity,
                    subject_key=request.subject_key,
                    requested_at=response.requested_at,
                    fetched_at=response.fetched_at,
                    as_of_at=response.as_of_at,
                    media_type=str(
                        response.response_metadata.get("media_type", "application/json")
                    ),
                    byte_count=len(response.payload),
                    object_uri=relative.as_posix(),
                    request_parameters=request_parameters,
                    response_metadata={
                        **response.response_metadata,
                        "provider_key": provider_key,
                        "parser_version": response.parser_version,
                    },
                )
            )
        return DailyRawSnapshotPublication(
            snapshot_id=snapshot_id,
            artifact_id=artifact_id,
            payload_hash=payload_hash,
            storage_uri=relative.as_posix(),
            reused=False,
        )


class DailyRawAcquisitionRunner:
    """Fetch and persist every planned subject before cleaning can begin."""

    def __init__(
        self,
        snapshots: DailyRawSnapshotService,
        *,
        providers: DailySeriesProviderRegistry,
    ) -> None:
        self._snapshots = snapshots
        self._providers = providers

    def run(
        self,
        *,
        run_id: uuid.UUID,
        scope_artifact_id: uuid.UUID,
        plan: DailyRefreshPlan,
    ) -> tuple[DailyRawSnapshotPublication, ...]:
        if plan.dry_run:
            raise ValueError("dry-run refresh plan cannot acquire provider data")
        publications: list[DailyRawSnapshotPublication] = []
        for acquisition in plan.acquisition_slices:
            provider = self._providers.provider(acquisition.provider_key)
            request = provider_request(acquisition)
            response = provider.fetch(request)
            publications.append(
                self._snapshots.publish(
                    run_id=run_id,
                    provider_key=provider.provider_key,
                    request=request,
                    response=response,
                    scope_artifact_id=scope_artifact_id,
                )
            )
        return tuple(publications)


def _write_verified(target: Path, payload: bytes, expected_hash: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected_hash:
            raise ValueError("content-addressed daily raw object is corrupt")
        return
    descriptor, name = tempfile.mkstemp(prefix=".daily-raw-", dir=target.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        temporary.write_bytes(payload)
        if hashlib.sha256(temporary.read_bytes()).hexdigest() != expected_hash:
            raise ValueError("daily raw object checksum changed while writing")
        os.replace(temporary, target)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
