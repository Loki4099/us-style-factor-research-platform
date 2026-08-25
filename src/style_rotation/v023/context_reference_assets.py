from __future__ import annotations

import uuid
from contextlib import nullcontext
from dataclasses import asdict
from typing import Any, cast

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from style_rotation.lineage.service import ArtifactService, DependencyInput

_VERSION_NUMBER = 230000
_REFERENCE_ASSETS = (
    {
        "asset_key": "vix",
        "name": "Cboe Volatility Index",
        "asset_type": "index",
        "status": "active",
        "vendor_symbol": "^VIX",
        "tradability": "reference_only",
    },
)


class _BoundConnection:
    def __init__(self, connection: Connection) -> None:
        self._connection = connection

    def begin(self) -> nullcontext[Connection]:
        return nullcontext(self._connection)


def publish_context_reference_assets(engine: Engine) -> dict[str, Any]:
    semantic = {
        "contract_version": "v0.23.context_reference_assets.v1",
        "assets": list(_REFERENCE_ASSETS),
    }
    with engine.begin() as connection:
        registry_artifact_id = connection.execute(
            text(
                "SELECT artifact_id FROM catalog.asset_registry_release "
                "ORDER BY version_number DESC LIMIT 1"
            )
        ).scalar_one_or_none()
        if registry_artifact_id is None:
            raise ValueError("Publish the Asset Registry before Context reference assets")
        service = ArtifactService(cast(Engine, _BoundConnection(connection)))
        result = service.publish(
            artifact_type="catalog_master_data_release",
            artifact_key="v023_context_reference_asset_identity",
            version_number=_VERSION_NUMBER,
            semantic_payload=semantic,
            content_payload=semantic,
            dependencies=(DependencyInput(registry_artifact_id, "asset_registry_release", 0),),
            reason="publish v0.23 Context reference asset identities",
            draft_writer=_write_reference_assets,
        )
    payload = asdict(result)
    payload["artifact_id"] = str(result.artifact_id)
    payload["asset_count"] = len(_REFERENCE_ASSETS)
    return payload


def _write_reference_assets(connection: Connection, artifact_id: uuid.UUID) -> None:
    release_id = uuid.uuid4()
    connection.execute(
        text(
            "INSERT INTO catalog.master_data_release "
            "(master_data_release_id, artifact_id, release_key, version_number, as_of_date) "
            "VALUES (:id, :artifact_id, 'v023_context_reference_asset_identity', "
            ":version_number, DATE '2026-08-25')"
        ),
        {"id": release_id, "artifact_id": artifact_id, "version_number": _VERSION_NUMBER},
    )
    for item in _REFERENCE_ASSETS:
        existing = (
            connection.execute(
                text(
                    "SELECT asset_id, name, asset_type, status FROM catalog.asset "
                    "WHERE asset_key = :asset_key"
                ),
                {"asset_key": item["asset_key"]},
            )
            .mappings()
            .one_or_none()
        )
        expected = {key: item[key] for key in ("name", "asset_type", "status")}
        if existing is not None:
            if {key: existing[key] for key in expected} != expected:
                raise ValueError(f"Conflicting canonical asset identity: {item['asset_key']}")
            continue
        asset_id = uuid.uuid4()
        connection.execute(
            text(
                "INSERT INTO catalog.asset "
                "(asset_id, master_data_release_id, asset_key, name, asset_type, status) "
                "VALUES (:asset_id, :release_id, :asset_key, :name, :asset_type, :status)"
            ),
            {
                "asset_id": asset_id,
                "release_id": release_id,
                "asset_key": item["asset_key"],
                **expected,
            },
        )
        connection.execute(
            text(
                "INSERT INTO catalog.asset_identifier "
                "(asset_identifier_id, master_data_release_id, asset_id, "
                "identifier_type, identifier_value) "
                "VALUES (:id, :release_id, :asset_id, 'vendor_symbol', :vendor_symbol)"
            ),
            {
                "id": uuid.uuid4(),
                "release_id": release_id,
                "asset_id": asset_id,
                "vendor_symbol": item["vendor_symbol"],
            },
        )
