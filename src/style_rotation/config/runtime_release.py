"""One complete contract release per process, including isolated candidate runs.

Selecting a candidate does not activate Current Release. No component overrides
or identity rewrites are supported; a new process is required to change release.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from style_rotation.config.contract_release import (
    ContractKind,
    ContractReleaseManifest,
    load_contract_release,
)
from style_rotation.config.current_release import (
    current_release_manifest,
    validate_current_release_repository,
)


@dataclass(frozen=True)
class RuntimeContractRelease:
    path: Path
    manifest: ContractReleaseManifest
    sha256: str

    def component_path(self, kind: ContractKind) -> Path:
        return self.path.parent / next(c.path for c in self.manifest.components if c.kind == kind)

    def component_sha256(self, kind: ContractKind) -> str:
        return next(c.sha256 for c in self.manifest.components if c.kind == kind)


@lru_cache(maxsize=1)
def runtime_contract_release() -> RuntimeContractRelease:
    root = Path(__file__).resolve().parents[3]
    candidate = os.environ.get("STYLE_ROTATION_CANDIDATE_MANIFEST")
    if candidate:
        path = Path(candidate).resolve()
        # A candidate must be explicitly selected inside this checkout. The
        # active application still uses its separate Current Release gate.
        if not path.is_relative_to(root):
            raise ValueError("candidate_manifest_must_belong_to_checkout")
        manifest = load_contract_release(path)
        if manifest.governance.freeze_status != "candidate_not_active":
            raise ValueError("candidate_manifest_is_not_a_candidate")
    else:
        manifest = validate_current_release_repository(root)
        path = root / current_release_manifest().contract_release.manifest_path
    return RuntimeContractRelease(path, manifest, hashlib.sha256(path.read_bytes()).hexdigest())
