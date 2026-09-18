"""Copy and verify v0.25 storage; never deletes sources or switches runtime."""

import hashlib
import json
import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEST = Path(os.environ["LOCALAPPDATA"]) / "MigratoryBird"
REPORT = ROOT / "reports/v0.25/cleanup-storage-copy.json"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def copy_verified(source, destination):
    expected = digest(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if digest(destination) != expected:
            raise ValueError(f"destination conflict: {destination}")
    else:
        shutil.copy2(source, destination)
    if digest(destination) != expected:
        raise ValueError(f"copy mismatch: {destination}")
    return {
        "relative": str(destination.relative_to(DEST)),
        "bytes": source.stat().st_size,
        "sha256": expected,
    }


def main():
    activation = json.loads((ROOT / "deployment/active-runtime.json").read_bytes())
    old = Path(activation["output_root"])
    if old.resolve() == (DEST / "data/v025").resolve():
        raise ValueError("migration already activated; do not rerun")
    work = ROOT.parent / ".codex_work"
    pairs = [
        (old, DEST / "data/v025"),
        (ROOT / "data/v024", DEST / "archive/v024-data"),
        (old.parent.parent / "reports", DEST / "archive/v025-development-reports"),
        (work / "r6-preflight-pair-20260831", DEST / "archive/r6-preflight-pair-20260831"),
    ]
    pairs += [
        (p, DEST / "archive" / p.name) for p in sorted(work.glob("g4-ridge*20260901")) if p.is_dir()
    ]
    records = []
    for source, destination in pairs:
        assert source.is_dir(), source
        count = 0

        def fail_walk(error):
            raise error

        for parent, dirs, files in os.walk(source, followlinks=False, onerror=fail_walk):
            for name in dirs:
                p = Path(parent) / name
                if p.is_symlink() or p.is_junction():
                    raise ValueError(f"linked directory: {p}")
            for name in files:
                path = Path(parent) / name
                if path.is_symlink():
                    raise ValueError(f"linked file: {path}")
                item = copy_verified(path, destination / path.relative_to(source))
                item["source"] = str(path)
                records.append(item)
                count += 1
        print(json.dumps({"copied": str(source), "files": count}), flush=True)
    # Restore historical dataset visibility using exact manifest and object bytes.
    locations = json.loads((ROOT / "reports/v0.25/cleanup-dataset-locations.json").read_bytes())
    for entry in locations:
        target = DEST / "data/v025/asset-data" / entry["manifest_uri"]
        if not target.exists():
            source = ROOT / "data/v024" / entry["manifest_uri"]
            records.append(copy_verified(source, target))
        manifest = json.loads(target.read_bytes())
        for part in manifest["partitions"]:
            relative = Path(entry["object_root_uri"]) / part["relative_object_path"]
            target_object = DEST / "data/v025/asset-data" / relative
            if not target_object.exists():
                records.append(copy_verified(ROOT / "data/v024" / relative, target_object))
            assert digest(target_object) == part["payload_hash"], target_object
    REPORT.write_text(
        json.dumps(
            {
                "destination": str(DEST),
                "files": records,
                "dataset_manifests_verified": len(locations),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        json.dumps({"status": "verified", "copied_files": len(records), "report": str(REPORT)}),
        flush=True,
    )


if __name__ == "__main__":
    main()
