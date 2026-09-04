from __future__ import annotations

import json
from pathlib import Path

from style_rotation.config.current_release import (
    current_release_manifest,
    validate_current_release_repository,
)


def main() -> int:
    """Fail closed unless Current Release byte-binds one valid v0.24 contract release."""

    project_root = Path(__file__).resolve().parents[1]
    current = current_release_manifest()
    release = validate_current_release_repository(project_root)
    print(
        json.dumps(
            {
                "status": "validated",
                "release_key": release.release_key,
                "contract_version": release.contract_version,
                "contract_release_manifest": current.contract_release.manifest_path,
                "contract_release_sha256": current.contract_release.manifest_sha256,
                "database_transition": current.database_transition,
                "workers": list(current.workers),
                "components": [
                    {
                        "kind": component.kind,
                        "path": component.path,
                        "sha256": component.sha256,
                    }
                    for component in release.components
                ],
            },
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
