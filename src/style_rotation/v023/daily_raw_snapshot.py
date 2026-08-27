from __future__ import annotations

import hashlib
import json
import os
import tempfile
import uuid
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.data.refresh.planning import (
    DailyRefreshPlan,
    ProviderFetchRequest,
    ProviderRawResponse,
    provider_request,
)
from style_rotation.lineage.service import ArtifactService, DependencyInput
from style_rotation.v023.daily_series_providers import DailySeriesProviderRegistry


@dataclass(frozen=True, slots=True)
class DailyRawSnapshotPublication:
    snapshot_id: uuid.UUID
    artifact_id: uuid.UUID
    payload_hash: str
    storage_uri: str
    reused: bool


class DailyRawSnapshotService:
    def __init__(self, engine: Engine, *, object_root: Path) -> None:
        self._engine = engine
        self._root = object_root.resolve()

    def publish(
        self,
        *,
        run_id: uuid.UUID,
        provider_key: str,
        request: ProviderFetchRequest,
        response: ProviderRawResponse,
        scope_artifact_id: uuid.UUID,
    ) -> DailyRawSnapshotPublication:
        if not response.payload:
            raise ValueError("daily raw snapshot payload is empty")
        payload_hash = hashlib.sha256(response.payload).hexdigest()
        relative = Path(payload_hash[:2]) / f"{payload_hash}.raw"
        target = self._root / relative
        _write_verified(target, response.payload, payload_hash)
        snapshot_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"bird:v0.23:daily-raw:{run_id}:{request.subject_key}:"
            f"{request.request_fingerprint}:{payload_hash}",
        )
        document = {
            "run_id": str(run_id),
            "subject_key": request.subject_key,
            "provider_key": provider_key,
            "provider_symbol": request.provider_symbol,
            "request_fingerprint": request.request_fingerprint,
            "payload_hash": payload_hash,
            "storage_uri": relative.as_posix(),
            "requested_at": response.requested_at.isoformat(),
            "fetched_at": response.fetched_at.isoformat(),
            "as_of_at": response.as_of_at.isoformat(),
            "parser_version": response.parser_version,
            "response_metadata": response.response_metadata,
        }
        publication = ArtifactService(self._engine).publish(
            artifact_type="v023_daily_raw_snapshot",
            artifact_key=f"{run_id}:{request.subject_key}:{request.request_fingerprint[:16]}",
            version_number=1,
            semantic_payload=document,
            content_payload={**document, "byte_count": len(response.payload)},
            dependencies=(DependencyInput(scope_artifact_id, "refresh_scope", 0),),
            reason="publish exact v0.23 daily provider response",
            deterministic_artifact_id=True,
            draft_writer=partial(
                self._write,
                snapshot_id=snapshot_id,
                run_id=run_id,
                provider_key=provider_key,
                request=request,
                response=response,
                payload_hash=payload_hash,
                storage_uri=relative.as_posix(),
            ),
        )
        return DailyRawSnapshotPublication(
            snapshot_id=snapshot_id,
            artifact_id=publication.artifact_id,
            payload_hash=payload_hash,
            storage_uri=relative.as_posix(),
            reused=publication.reused,
        )

    @staticmethod
    def _write(
        connection: Connection,
        artifact_id: uuid.UUID,
        *,
        snapshot_id: uuid.UUID,
        run_id: uuid.UUID,
        provider_key: str,
        request: ProviderFetchRequest,
        response: ProviderRawResponse,
        payload_hash: str,
        storage_uri: str,
    ) -> None:
        connection.execute(
            text(
                "INSERT INTO data.v023_refresh_raw_snapshot (refresh_raw_snapshot_id,"
                "artifact_id,data_refresh_run_id,subject_key,provider_key,provider_symbol,"
                "request_fingerprint,payload_hash,storage_uri,byte_count,requested_at,"
                "fetched_at,as_of_at,parser_version,response_metadata) VALUES ("
                ":id,:artifact,:run,:subject,:provider,:symbol,:request,:hash,:uri,:bytes,"
                ":requested,:fetched,:asof,:parser,CAST(:metadata AS jsonb))"
            ),
            {
                "id": snapshot_id,
                "artifact": artifact_id,
                "run": run_id,
                "subject": request.subject_key,
                "provider": provider_key,
                "symbol": request.provider_symbol,
                "request": request.request_fingerprint,
                "hash": payload_hash,
                "uri": storage_uri,
                "bytes": len(response.payload),
                "requested": response.requested_at,
                "fetched": response.fetched_at,
                "asof": response.as_of_at,
                "parser": response.parser_version,
                "metadata": json.dumps(response.response_metadata, ensure_ascii=False),
            },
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
