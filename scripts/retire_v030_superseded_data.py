"""Gate retirement on release-bound frozen acceptance evidence; dry-run by default."""

import argparse
import hashlib
import json
from pathlib import Path

from sqlalchemy import create_engine

from style_rotation.data.ingestion.lake import DockerVolumeBlobStore
from style_rotation.data.retirement import retire


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument(
        "--evidence-dir", type=Path, default=Path("reports/v0.30/p1/unified-migration/acceptance")
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = args.evidence_dir.resolve()
    if not output.is_relative_to((root / "reports").resolve()):
        raise ValueError("retirement_evidence_must_be_inside_project_reports")
    cfg = json.loads((root / "deployment/v030-runtime.json").read_bytes())
    engine = create_engine(cfg["database_url"], hide_parameters=True)
    if args.apply:
        freeze = json.loads((output / "freeze.json").read_bytes())
        from style_rotation.config.current_release import current_release_manifest

        if (
            freeze.get("release_sha256")
            != current_release_manifest().contract_release.manifest_sha256
        ):
            raise ValueError("retirement_evidence_release_differs")
        if any(
            not (root / name).resolve().is_relative_to(root)
            or not (root / name).is_file()
            or hashlib.sha256((root / name).read_bytes()).hexdigest() != digest
            for name, digest in freeze["files"].items()
        ):
            raise ValueError("retirement_requires_unchanged_frozen_code")
        required = [
            "unit-result.json",
            "frontend-result.json",
            "integration-result.json",
            "client-automatic-update.json",
            "product-results.json",
            "idle-restart.json",
            "http-experiment-sp500_mom12_7_ridge_h5_defense.json",
            "cn-experiment-result.json",
        ]
        freeze_hash = hashlib.sha256((output / "freeze.json").read_bytes()).hexdigest()
        for name in required:
            evidence = json.loads((output / name).read_bytes())
            if evidence.get("freeze_sha256") != freeze_hash:
                raise ValueError("retirement_acceptance_freeze_differs:" + name)
            if not evidence.get("passed", False):
                raise ValueError("retirement_acceptance_incomplete:" + name)
    result = retire(
        engine,
        Path(cfg["output_root"]) / "asset-data",
        DockerVolumeBlobStore() if args.apply else None,
        apply=args.apply,
    )
    output.mkdir(parents=True, exist_ok=True)
    (output / ("retirement-applied.json" if args.apply else "retirement-dry-run.json")).write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    print(json.dumps(result))


if __name__ == "__main__":
    main()
