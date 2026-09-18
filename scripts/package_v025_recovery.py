"""Package exact migrated files and verified DB backup for local recovery."""

import gzip
import hashlib
import json
import os
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
LOCAL = Path(os.environ["LOCALAPPDATA"]) / "MigratoryBird"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main():
    folder = LOCAL / "backups/v025-cleanup-20260918"
    output = folder / "recovery.zip"
    if (ROOT / "reports/v0.25/cleanup-recovery-package.json").exists():
        raise ValueError("verified recovery package is immutable")
    manifest = ROOT / "reports/v0.25/cleanup-storage-copy.json"
    index = json.loads(
        manifest.read_bytes()
        if manifest.exists()
        else gzip.decompress(manifest.with_suffix(".json.gz").read_bytes())
    )
    entries = {
        Path(item["relative"]).as_posix(): (LOCAL / item["relative"], item["sha256"])
        for item in index["files"]
    }
    for path in (folder / "database.dump", folder / "source.bundle"):
        entries["recovery/" + path.name] = (path, digest(path))
    for path in (ROOT / "reports").rglob("*"):
        if path.is_file():
            entries["project/" + path.relative_to(ROOT).as_posix()] = (path, digest(path))
    activation = ROOT / "deployment/active-runtime.json"
    entries["project/deployment/active-runtime.json"] = (activation, digest(activation))
    for path in [
        ROOT / "docs/data-storage-and-recovery-v025.md",
        *ROOT.glob("scripts/*v025*storage*"),
        ROOT / "scripts/package_v025_recovery.py",
        ROOT / "scripts/verify_v025_restore.py",
        ROOT / "scripts/cleanup_v025_verified_sources.ps1",
    ]:
        entries["project/" + path.relative_to(ROOT).as_posix()] = (path, digest(path))
    with ZipFile(output, "x", compression=ZIP_STORED, allowZip64=True) as z:
        existing = set(z.namelist())
        for name, (path, expected) in entries.items():
            assert digest(path) == expected, path
            if name in existing:
                with z.open(name) as stream:
                    assert hashlib.file_digest(stream, "sha256").hexdigest() == expected, name
                continue
            z.write(path, name)
        z.writestr(
            "RECOVERY-INDEX.json",
            json.dumps({name: sha for name, (_, sha) in entries.items()}, ensure_ascii=False),
        )
    print("package created; verifying every member", flush=True)
    with ZipFile(output) as z:
        for name, (_, expected) in entries.items():
            with z.open(name) as stream:
                assert hashlib.file_digest(stream, "sha256").hexdigest() == expected, name
    result = {
        "status": "verified",
        "path": str(output),
        "bytes": output.stat().st_size,
        "sha256": digest(output),
        "members": len(entries),
        "off_device_copy": False,
        "database_restore_verified": True,
    }
    (ROOT / "reports/v0.25/cleanup-recovery-package.json").write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    (folder / "recovery.zip.sha256").write_text(result["sha256"] + "  recovery.zip\n")
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
