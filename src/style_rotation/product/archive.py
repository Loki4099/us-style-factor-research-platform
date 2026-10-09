"""Verified, non-executable archives of the existing Product store before retirement."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path
from typing import Any, cast

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, MetaData, Table, inspect, select

from style_rotation.persistence.v024_schema import V024_METADATA
from style_rotation.product.timing import TIMING_METADATA


class ProductArchiveError(ValueError):
    pass


class ArchivedProductVersion(BaseModel):
    product_key: str
    product_version_id: str
    version_number: int


class ProductArchiveReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    archive_id: str
    archive_sha256: str
    product_keys: tuple[str, ...]
    file_count: int
    byte_count: int
    verified: bool
    versions: tuple[ArchivedProductVersion, ...] = ()


def _encoded(value: Any) -> bytes:
    return json.dumps(
        value,
        default=str,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _hash(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _product_snapshot(metadata: dict[str, list[dict[str, Any]]], key: str) -> dict[str, Any]:
    definitions = [r for r in metadata["product.product_definition"] if r["product_key"] == key]
    if len(definitions) != 1:
        raise ProductArchiveError("archive_product_not_found")
    definition = definitions[0]["product_definition_id"]
    versions = {
        r["product_version_id"]
        for r in metadata["product.product_version"]
        if r["product_definition_id"] == definition
    }
    evidence = {
        r["product_research_evidence_id"]
        for r in metadata["product.research_evidence"]
        if r["product_version_id"] in versions
    }
    recommendations = {
        r["product_recommendation_id"]
        for r in metadata["product.recommendation"]
        if r["product_version_id"] in versions
    }
    return {
        name: [
            r
            for r in rows
            if r.get("product_definition_id") == definition
            or r.get("product_version_id") in versions
            or r.get("product_research_evidence_id") in evidence
            or r.get("product_recommendation_id") in recommendations
        ]
        for name, rows in metadata.items()
    }


class ProductArchiveService:
    def __init__(self, engine: Engine, *, product_root: Path):
        self.engine = engine
        self.root = product_root.resolve()
        self.archives = self.root.parent / "product-archives"

    def metadata(self) -> dict[str, list[dict[str, Any]]]:
        result = {}
        with self.engine.connect() as connection:
            if connection.dialect.name == "postgresql":
                connection = connection.execution_options(isolation_level="REPEATABLE READ")
            tables = [
                t
                for t in V024_METADATA.tables.values()
                if t.schema == "product" or t.fullname == "ops.product_run"
            ]
            tables.extend(TIMING_METADATA.tables.values())
            inspector = inspect(connection)
            if self.engine.url.database == "style_rotation_v030_candidate":
                # Candidate columns/tables are deliberately absent from frozen
                # v0.26 metadata. Archive the actual store, including run inputs.
                names = {(t.schema, t.name) for t in tables}
                names.update(
                    ("product", name) for name in inspector.get_table_names(schema="product")
                )
                tables = [
                    Table(
                        name, MetaData(), schema=schema, autoload_with=connection, resolve_fks=False
                    )
                    for schema, name in sorted(names)
                    if inspector.has_table(name, schema=schema)
                ]
            for table in tables:
                if not inspector.has_table(table.name, schema=table.schema):
                    continue
                rows = [dict(r) for r in connection.execute(select(table)).mappings()]
                result[table.fullname] = sorted(
                    json.loads(_encoded(rows)), key=lambda r: _encoded(r)
                )
        return result

    def create(self) -> ProductArchiveReceipt:
        metadata = self.metadata()
        files = {}
        if self.root.exists():
            for path in sorted(self.root.rglob("*")):
                if not path.is_file():
                    continue
                if not path.resolve().is_relative_to(self.root):
                    raise ProductArchiveError("archive_payload_escapes_product_root")
                files[path.relative_to(self.root).as_posix()] = {
                    "sha256": _hash(path.read_bytes()),
                    "bytes": path.stat().st_size,
                }
        # Verify persisted references, not merely the bytes we happened to discover.
        for table, uri_field, hash_field in [
            ("product.research_evidence", "manifest_uri", "manifest_hash"),
            ("product.research_evidence_partition", "object_uri", "payload_hash"),
            ("product.model_state", "state_payload_uri", "state_payload_hash"),
        ]:
            for row in metadata.get(table, []):
                name = row[uri_field]
                if name not in files or files[name]["sha256"] != row[hash_field]:
                    raise ProductArchiveError(
                        f"archive_persisted_evidence_missing_or_corrupt:{name}"
                    )
        manifest = {
            "schema": "migratory_bird.product_archive.v1",
            "metadata_sha256": _hash(_encoded(metadata)),
            "files": files,
            "products": {
                r["product_key"]: _hash(_encoded(_product_snapshot(metadata, r["product_key"])))
                for r in metadata["product.product_definition"]
            },
        }
        archive_id = _hash(_encoded(manifest))
        self.archives.mkdir(parents=True, exist_ok=True)
        destination = self.path(archive_id)
        if not destination.exists():
            handle, name = tempfile.mkstemp(prefix=".archive-", suffix=".zip", dir=self.archives)
            os.close(handle)
            temporary = Path(name)
            try:
                with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    archive.writestr("manifest.json", _encoded(manifest))
                    archive.writestr("metadata.json", _encoded(metadata))
                    for name in files:
                        archive.write(self.root / name, "payloads/" + name)
                self._verify(temporary, archive_id)
                os.replace(temporary, destination)
            finally:
                if temporary.exists():
                    temporary.unlink()
        return self.verify(archive_id)

    def path(self, archive_id: str) -> Path:
        if len(archive_id) != 64 or any(c not in "0123456789abcdef" for c in archive_id):
            raise ProductArchiveError("archive_identity_invalid")
        return self.archives / f"{archive_id}.zip"

    def _verify(self, path: Path, archive_id: str) -> dict[str, Any]:
        if not path.is_file():
            raise ProductArchiveError("archive_not_found")
        with zipfile.ZipFile(path) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            if _hash(_encoded(manifest)) != archive_id:
                raise ProductArchiveError("archive_manifest_hash_mismatch")
            if _hash(archive.read("metadata.json")) != manifest["metadata_sha256"]:
                raise ProductArchiveError("archive_metadata_hash_mismatch")
            expected = {
                "manifest.json",
                "metadata.json",
                *("payloads/" + name for name in manifest["files"]),
            }
            if set(archive.namelist()) != expected or len(archive.namelist()) != len(expected):
                raise ProductArchiveError("archive_file_inventory_mismatch")
            for name, info in manifest["files"].items():
                payload = archive.read("payloads/" + name)
                if _hash(payload) != info["sha256"] or len(payload) != info["bytes"]:
                    raise ProductArchiveError("archive_payload_hash_mismatch")
        return cast(dict[str, Any], manifest)

    def verify(self, archive_id: str) -> ProductArchiveReceipt:
        path = self.path(archive_id)
        manifest = self._verify(path, archive_id)
        with zipfile.ZipFile(path) as archive:
            metadata = json.loads(archive.read("metadata.json"))
        keys = {
            r["product_definition_id"]: r["product_key"]
            for r in metadata["product.product_definition"]
        }
        versions = tuple(
            ArchivedProductVersion(
                product_key=keys[r["product_definition_id"]],
                product_version_id=r["product_version_id"],
                version_number=r["version_number"],
            )
            for r in metadata["product.product_version"]
        )
        return ProductArchiveReceipt(
            versions=versions,
            archive_id=archive_id,
            archive_sha256=_hash(path.read_bytes()),
            product_keys=tuple(sorted(manifest["products"])),
            file_count=len(manifest["files"]),
            byte_count=path.stat().st_size,
            verified=True,
        )

    def require_unchanged_product(self, archive_id: str, product_key: str) -> None:
        manifest = self._verify(self.path(archive_id), archive_id)
        current = _hash(_encoded(_product_snapshot(self.metadata(), product_key)))
        if manifest["products"].get(product_key) != current:
            raise ProductArchiveError("archive_product_changed_export_again_before_retirement")
