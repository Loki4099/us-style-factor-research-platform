from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class CatalogBinding:
    catalog_version: str
    manifest_path: str
    manifest_sha256: str


@dataclass(frozen=True, slots=True)
class FactorLibraryBinding(CatalogBinding):
    active_definition_count: int


@dataclass(frozen=True, slots=True)
class ResearchPolicy:
    warmup_start: str
    evaluation_start: str
    price_basis: str
    supported_frequencies: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CurrentReleaseManifest:
    schema: str
    release_key: str
    system_version: str
    display_version: str
    api_contract_version: str
    workspace_compatibility_epoch: str
    active_instance_started_at: datetime
    database_baseline_identity: str
    runtime_catalog: CatalogBinding
    factor_library: FactorLibraryBinding
    research_policy: ResearchPolicy
    workers: tuple[str, ...]
    fingerprint: str


def _require_keys(document: dict[str, Any], expected: set[str], *, scope: str) -> None:
    actual = set(document)
    if actual != expected:
        raise ValueError(
            f"Current Release {scope} keys differ: "
            f"missing={sorted(expected - actual)}, extra={sorted(actual - expected)}"
        )


@lru_cache(maxsize=1)
def current_release_manifest() -> CurrentReleaseManifest:
    raw = files("style_rotation.config").joinpath("current_release.json").read_bytes()
    document = json.loads(raw)
    if not isinstance(document, dict):
        raise ValueError("Current Release Manifest must be a JSON object")
    _require_keys(
        document,
        {
            "schema",
            "release_key",
            "system_version",
            "display_version",
            "api_contract_version",
            "workspace_compatibility_epoch",
            "active_instance_started_at",
            "database_baseline_identity",
            "runtime_catalog",
            "factor_library",
            "research_policy",
            "workers",
        },
        scope="root",
    )
    runtime = document["runtime_catalog"]
    factor = document["factor_library"]
    policy = document["research_policy"]
    if (
        not isinstance(runtime, dict)
        or not isinstance(factor, dict)
        or not isinstance(policy, dict)
    ):
        raise ValueError("Current Release nested bindings must be JSON objects")
    _require_keys(
        runtime,
        {"catalog_version", "manifest_path", "manifest_sha256"},
        scope="runtime_catalog",
    )
    _require_keys(
        factor,
        {"catalog_version", "manifest_path", "manifest_sha256", "active_definition_count"},
        scope="factor_library",
    )
    _require_keys(
        policy,
        {"warmup_start", "evaluation_start", "price_basis", "supported_frequencies"},
        scope="research_policy",
    )
    canonical = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    active_instance_started_at = datetime.fromisoformat(
        str(document["active_instance_started_at"]).replace("Z", "+00:00")
    )
    if active_instance_started_at.tzinfo is None:
        raise ValueError("Current Release active instance cutoff must be timezone-aware")
    return CurrentReleaseManifest(
        schema=str(document["schema"]),
        release_key=str(document["release_key"]),
        system_version=str(document["system_version"]),
        display_version=str(document["display_version"]),
        api_contract_version=str(document["api_contract_version"]),
        workspace_compatibility_epoch=str(document["workspace_compatibility_epoch"]),
        active_instance_started_at=active_instance_started_at,
        database_baseline_identity=str(document["database_baseline_identity"]),
        runtime_catalog=CatalogBinding(**runtime),
        factor_library=FactorLibraryBinding(**factor),
        research_policy=ResearchPolicy(
            warmup_start=str(policy["warmup_start"]),
            evaluation_start=str(policy["evaluation_start"]),
            price_basis=str(policy["price_basis"]),
            supported_frequencies=tuple(str(item) for item in policy["supported_frequencies"]),
        ),
        workers=tuple(str(item) for item in document["workers"]),
        fingerprint=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )


def validate_current_release_repository(project_root: Path) -> None:
    manifest = current_release_manifest()
    for binding in (manifest.runtime_catalog, manifest.factor_library):
        path = project_root / binding.manifest_path
        if not path.is_file():
            raise ValueError(f"Current Release binding is missing: {binding.manifest_path}")
        observed = hashlib.sha256(path.read_bytes()).hexdigest()
        if observed != binding.manifest_sha256:
            raise ValueError(f"Current Release binding hash differs: {binding.manifest_path}")
