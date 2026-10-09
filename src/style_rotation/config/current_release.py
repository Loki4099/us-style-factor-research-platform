from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from typing import Any

from style_rotation.config.contract_release import (
    ContractKind,
    ContractReleaseManifest,
    load_contract_release,
)


@dataclass(frozen=True, slots=True)
class ContractReleaseBinding:
    manifest_path: str
    manifest_sha256: str


@dataclass(frozen=True, slots=True)
class CurrentReleaseManifest:
    schema: str
    release_key: str
    system_version: str
    display_version: str
    api_contract_version: str
    workspace_epoch: str
    active_instance_started_at: datetime
    database_transition: str
    contract_release: ContractReleaseBinding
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
            "workspace_epoch",
            "active_instance_started_at",
            "database_transition",
            "contract_release",
            "workers",
        },
        scope="root",
    )
    if document["schema"] != "migratory_bird.current_release.v2":
        raise ValueError("Current Release uses an unsupported schema")
    version = document["system_version"]
    if version not in {"0.24.0", "0.25.0", "0.26.0", "0.30.0"}:
        raise ValueError("Unsupported Current Release version")
    display = "v" + version.removesuffix(".0")
    if (
        document["release_key"] != "MigratoryBird-" + display
        or document["display_version"] != display
    ):
        raise ValueError("Current Release version fields differ")
    if document["api_contract_version"] != "v2":
        raise ValueError("Current Release API contract differs from v2")
    if document["workspace_epoch"] != "MigratoryBird-" + display:
        raise ValueError("Current Release workspace epoch differs")
    transition = {
        "0.24.0": "v024_database_baseline_active",
        "0.25.0": "v025_verified_database_active",
        "0.26.0": "v026_verified_database_active",
        "0.30.0": "v030_verified_database_active",
    }[version]
    if document["database_transition"] != transition:
        raise ValueError("Current Release database activation differs")
    binding = document["contract_release"]
    if not isinstance(binding, dict):
        raise ValueError("Current Release contract binding must be an object")
    _require_keys(
        binding,
        {"manifest_path", "manifest_sha256"},
        scope="contract_release",
    )
    canonical_manifest = (
        f"{display}/contracts/contract_release.v{version}.json"
        if version in {"0.26.0", "0.30.0"}
        else f"{display}/contract_release.v{version}.json"
    )
    if binding["manifest_path"] != canonical_manifest:
        raise ValueError("Current Release points outside the canonical v0.24 contract release")
    if not isinstance(binding["manifest_sha256"], str) or len(binding["manifest_sha256"]) != 64:
        raise ValueError("Current Release contract manifest hash is invalid")
    if document["workers"] != ["api"]:
        raise ValueError("Current Release worker set differs from the v0.24 contract scope")
    timestamp = datetime.fromisoformat(
        str(document["active_instance_started_at"]).replace("Z", "+00:00")
    )
    if timestamp.tzinfo is None:
        raise ValueError("Current Release active instance cutoff must be timezone-aware")
    canonical = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return CurrentReleaseManifest(
        schema=str(document["schema"]),
        release_key=str(document["release_key"]),
        system_version=str(document["system_version"]),
        display_version=str(document["display_version"]),
        api_contract_version=str(document["api_contract_version"]),
        workspace_epoch=str(document["workspace_epoch"]),
        active_instance_started_at=timestamp,
        database_transition=str(document["database_transition"]),
        contract_release=ContractReleaseBinding(**binding),
        workers=tuple(str(item) for item in document["workers"]),
        fingerprint=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    )


def validate_current_release_repository(project_root: Path) -> ContractReleaseManifest:
    current = current_release_manifest()
    manifest_path = project_root / current.contract_release.manifest_path
    if not manifest_path.is_file():
        raise ValueError(
            "Current Release contract manifest is missing: "
            f"{current.contract_release.manifest_path}"
        )
    observed = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    if observed != current.contract_release.manifest_sha256:
        raise ValueError("Current Release contract manifest hash differs")
    release = load_contract_release(manifest_path)
    if (
        release.release_key != current.release_key
        or release.contract_version != current.system_version
    ):
        raise ValueError("Current Release pointer and contract release identity differ")
    return release


@lru_cache(maxsize=1)
def current_contract_release() -> ContractReleaseManifest:
    """Return the byte-verified contract release used by this checkout."""

    project_root = Path(__file__).resolve().parents[3]
    return validate_current_release_repository(project_root)


def current_contract_component_sha256(kind: ContractKind) -> str:
    """Resolve one component hash without conflating it with the release hash."""

    matches = tuple(
        item.sha256 for item in current_contract_release().components if item.kind == kind
    )
    if len(matches) != 1:  # pragma: no cover - the release model already guards this
        raise ValueError(f"Current Release does not contain exactly one {kind} component")
    return matches[0]


def require_current_worker(worker_key: str) -> None:
    """Reject executable workers that are outside the one current process set."""

    current = current_release_manifest()
    if worker_key not in current.workers:
        raise RuntimeError(
            "v0.24_worker_not_declared: "
            f"{worker_key} is unavailable while {current.release_key} declares "
            f"workers={list(current.workers)}"
        )


def require_current_database_runtime(operation: str) -> None:
    """Admit database mutations only through the activated v0.24 baseline."""

    current = current_release_manifest()
    if current.database_transition not in {
        "v024_database_baseline_active",
        "v025_verified_database_active",
        "v026_verified_database_active",
        "v030_verified_database_active",
    }:
        raise RuntimeError(
            "v0.24_database_baseline_unavailable: "
            f"{operation} is blocked outside the active v0.24 baseline"
        )
